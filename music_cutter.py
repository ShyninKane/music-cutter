#!/usr/bin/env python3
"""
music_cutter.py — Split an audio/video album file into individual tracks.

Single-file mode:
    python music_cutter.py <album_file> <timestamps_file> [options]

Folder mode (process all paired albums in a directory):
    python music_cutter.py --input-dir <dir> --output-dir <dir> [options]

    In folder mode the script looks for audio/video files in --input-dir and
    pairs each one with a same-named .txt timestamps file in the same directory.
    Example: "Dark Side of the Moon.flac" is paired with
             "Dark Side of the Moon.txt"

Timestamps file format (YouTube style):
    0:00 Track Name
    3:13 - Another Track
    57:56 fantasy keys - Teldrassil - piano
    1:02:34 Long Album Track
"""

import argparse
import math
import re
import struct
import subprocess
import sys
from pathlib import Path

# Ensure the terminal can print any Unicode character regardless of system locale.
if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
if hasattr(sys.stderr, 'reconfigure'):
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')


# Characters illegal in filenames on Windows, macOS, or Linux
_ILLEGAL_FILENAME_CHARS = re.compile(r'[\\/:*?"<>|]')
_MAX_FILENAME_LENGTH = 200

# Audio/video extensions recognised in folder mode
_MEDIA_EXTENSIONS = {
    '.mp3', '.flac', '.wav', '.aac', '.ogg', '.opus',
    '.m4a', '.wma', '.aiff', '.ape', '.alac',
    '.mp4', '.mkv', '.webm', '.avi', '.mov',
}

# YouTube-style timestamp: optional hours, required MM:SS, optional " - " or " " before name
# Examples:
#   0:00 Track Name
#   3:13 - Another Track
#   57:56 fantasy keys - Teldrassil
#   1:02:34 Long Track
_TIMESTAMP_LINE = re.compile(
    r'^(\d{1,2}:\d{2}(?::\d{2})?)'   # timestamp (H:MM:SS or M:SS)
    r'(?:\s+-\s+|\s+)'                 # separator: " - " or plain space
    r'(.+)$'                           # track name (rest of line)
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def parse_timestamp(ts: str) -> float:
    """Convert a timestamp string (H:MM:SS or M:SS) to total seconds."""
    parts = ts.split(':')
    if len(parts) == 2:
        minutes, seconds = parts
        return int(minutes) * 60 + float(seconds)
    elif len(parts) == 3:
        hours, minutes, seconds = parts
        return int(hours) * 3600 + int(minutes) * 60 + float(seconds)
    else:
        raise ValueError(f"Unrecognised timestamp format: {ts!r}")


def format_timestamp(seconds: float) -> str:
    """Format seconds as HH:MM:SS.mmm for ffmpeg -ss / -to arguments."""
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = seconds % 60
    return f"{h:02d}:{m:02d}:{s:06.3f}"


def sanitize_filename(name: str) -> str:
    """Remove illegal characters and truncate to a safe length."""
    name = _ILLEGAL_FILENAME_CHARS.sub('_', name)
    name = name.strip('. ')  # leading/trailing dots and spaces cause issues on Windows
    return name[:_MAX_FILENAME_LENGTH] if name else 'track'


def parse_timestamps_file(path: Path) -> list[tuple[float, str]]:
    """
    Parse a YouTube-style timestamps file.

    Returns a list of (start_seconds, track_name) tuples, sorted by start time.
    Raises SystemExit if no valid entries are found.
    """
    tracks = []
    for lineno, raw_line in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
        line = raw_line.strip()
        if not line or line.startswith('#'):
            continue
        m = _TIMESTAMP_LINE.match(line)
        if not m:
            print(f"  Warning: skipping unrecognised line {lineno}: {raw_line!r}")
            continue
        ts_str, name = m.group(1), m.group(2).strip()
        try:
            start = parse_timestamp(ts_str)
        except ValueError as e:
            print(f"  Warning: skipping line {lineno} — {e}")
            continue
        tracks.append((start, name))

    if not tracks:
        raise SystemExit(f"Error: no valid timestamp entries found in '{path}'.")

    tracks.sort(key=lambda t: t[0])
    return tracks


def get_duration(album_file: Path) -> float:
    """Use ffprobe to get the duration of the album file in seconds."""
    result = subprocess.run(
        [
            'ffprobe', '-v', 'error',
            '-show_entries', 'format=duration',
            '-of', 'default=noprint_wrappers=1:nokey=1',
            str(album_file),
        ],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise SystemExit(
            f"Error: ffprobe failed to read '{album_file}'.\n{result.stderr.strip()}"
        )
    try:
        return float(result.stdout.strip())
    except ValueError:
        raise SystemExit(
            f"Error: could not parse duration from ffprobe output: {result.stdout!r}"
        )


def build_ffmpeg_cmd(
    album_file: Path,
    start: float,
    end: float,
    output_file: Path,
    lossless: bool,
    bitrate: str,
    track_name: str,
    track_number: int | None,
    track_total: int | None,
) -> list[str]:
    """Build the ffmpeg command for extracting one track segment."""
    cmd = [
        'ffmpeg', '-y',                      # overwrite output without prompting
        '-ss', format_timestamp(start),
        '-to', format_timestamp(end),
        '-i', str(album_file),
        '-map', '0:a',                       # audio stream only (drops video)
        '-vn',                               # no video
    ]

    if lossless:
        cmd += ['-c:a', 'copy']
    else:
        cmd += ['-c:a', 'libmp3lame', '-b:a', bitrate, '-q:a', '0',
                '-id3v2_version', '3']       # write proper ID3v2.3 tags for MP3

    cmd += ['-map_metadata', '-1']           # strip source container metadata
    cmd += ['-metadata', f'title={track_name}']
    if track_number is not None:
        track_tag = f'{track_number}/{track_total}' if track_total else str(track_number)
        cmd += ['-metadata', f'track={track_tag}']

    cmd.append(str(output_file))
    return cmd


def unique_output_path(path: Path) -> Path:
    """If path already exists, append a numeric suffix until the name is unique."""
    if not path.exists():
        return path
    stem, suffix = path.stem, path.suffix
    i = 2
    while True:
        candidate = path.with_name(f"{stem} ({i}){suffix}")
        if not candidate.exists():
            return candidate
        i += 1


def refine_timestamp(
    album_file: Path,
    estimated: float,
    window: float = 3.0,
    sample_rate: int = 8000,
    chunk_ms: int = 50,
) -> tuple[float, float]:
    """
    Refine an estimated track boundary by finding the minimum-RMS point in a
    window around it — i.e. the silence or fade between two tracks.

    Decodes a short PCM window via ffmpeg (mono, 8 kHz, 16-bit) and splits it
    into chunk_ms-sized frames. Returns (refined_time, delta) where delta is
    the signed correction in seconds.

    Falls back to the original estimate if ffmpeg fails or returns no audio.
    The first timestamp (0.0) is never refined — it is always the album start.
    """
    if estimated == 0.0:
        return estimated, 0.0

    search_start = max(0.0, estimated - window)
    search_end = estimated + window

    result = subprocess.run(
        [
            'ffmpeg', '-v', 'error',
            '-ss', format_timestamp(search_start),
            '-to', format_timestamp(search_end),
            '-i', str(album_file),
            '-map', '0:a',
            '-ac', '1',              # mono
            '-ar', str(sample_rate),
            '-f', 's16le',           # signed 16-bit little-endian PCM
            'pipe:1',
        ],
        capture_output=True,
    )

    pcm = result.stdout
    bytes_per_sample = 2
    samples_per_chunk = max(1, int(sample_rate * chunk_ms / 1000))
    chunk_bytes = samples_per_chunk * bytes_per_sample

    num_chunks = len(pcm) // chunk_bytes
    if num_chunks == 0:
        return estimated, 0.0

    min_rms = float('inf')
    min_idx = 0

    for i in range(num_chunks):
        offset = i * chunk_bytes
        frame = pcm[offset:offset + chunk_bytes]
        n = len(frame) // bytes_per_sample
        samples = struct.unpack_from(f'<{n}h', frame)
        rms = math.sqrt(sum(s * s for s in samples) / n)
        if rms < min_rms:
            min_rms = rms
            min_idx = i

    # Centre of the quietest chunk, converted back to absolute time
    refined = search_start + (min_idx + 0.5) * chunk_ms / 1000
    delta = refined - estimated
    return refined, delta


def find_pairs(input_dir: Path) -> list[tuple[Path, Path]]:
    """
    Scan input_dir for media files and pair each with a same-named .txt file.

    Returns a list of (album_file, timestamps_file) tuples.
    Files without a matching .txt are skipped with a warning.
    """
    pairs = []
    for media_file in sorted(input_dir.iterdir()):
        if media_file.suffix.lower() not in _MEDIA_EXTENSIONS:
            continue
        ts_file = media_file.with_suffix('.txt')
        if ts_file.exists():
            pairs.append((media_file, ts_file))
        else:
            print(f"  Warning: no timestamps file for '{media_file.name}' — skipping.")
    return pairs


# ---------------------------------------------------------------------------
# Core processing
# ---------------------------------------------------------------------------

def process_album(
    album_file: Path,
    timestamps_file: Path,
    output_dir: Path,
    lossless: bool,
    bitrate: str,
    numbering: bool,
    refine: bool = False,
    refine_window: float = 3.0,
) -> bool:
    """
    Extract all tracks from a single album file.

    Returns True on success, False if any track fails.
    """
    print(f"\n=== {album_file.name} ===")

    # Parse timestamps
    print(f"  Parsing '{timestamps_file.name}' ...")
    tracks = parse_timestamps_file(timestamps_file)
    print(f"  Found {len(tracks)} track(s).")

    # Get album duration
    album_duration = get_duration(album_file)

    # Determine output extension
    out_ext = album_file.suffix.lower() if lossless else '.mp3'
    if not out_ext:
        out_ext = '.mka'

    # Prepare output directory
    output_dir.mkdir(parents=True, exist_ok=True)
    print(f"  Output -> '{output_dir}'")

    # Optionally refine timestamps before extraction
    if refine:
        print("  Refining timestamps ...")
        refined_tracks = []
        for idx, (start, name) in enumerate(tracks, 1):
            new_start, delta = refine_timestamp(album_file, start, window=refine_window)
            sign = '+' if delta >= 0 else '-'
            print(f"    [{idx}/{len(tracks)}] {name}: {format_timestamp(start)}"
                  f" -> {format_timestamp(new_start)}  ({sign}{abs(delta):.2f}s)")
            refined_tracks.append((new_start, name))
        tracks = refined_tracks
        print()

    # Extract each track
    total = len(tracks)
    pad = len(str(total))
    success = True

    print()
    for idx, (start, name) in enumerate(tracks, 1):
        end = tracks[idx][0] if idx < total else album_duration

        safe_name = sanitize_filename(name)
        filename = (
            f"{idx:0{pad}d} - {safe_name}{out_ext}" if numbering
            else f"{safe_name}{out_ext}"
        )
        output_path = output_dir / filename

        print(f"  [{idx}/{total}] {name}  ({format_timestamp(start)} -> {format_timestamp(end)})")

        cmd = build_ffmpeg_cmd(
            album_file=album_file,
            start=start,
            end=end,
            output_file=output_path,
            lossless=lossless,
            bitrate=bitrate,
            track_name=name,
            track_number=idx,
            track_total=total,
        )

        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode != 0:
            print(f"  ERROR: ffmpeg failed for track {idx}.")
            print(result.stderr[-1000:])
            success = False
            break

    if success:
        print(f"\n  Done. {total} track(s) written to '{output_dir}'.")

    return success


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def check_tools() -> None:
    """Verify ffmpeg and ffprobe are available on PATH."""
    for tool in ('ffmpeg', 'ffprobe'):
        result = subprocess.run([tool, '-version'], capture_output=True)
        if result.returncode != 0:
            raise SystemExit(
                f"Error: '{tool}' was not found on PATH. "
                "Install FFmpeg: https://ffmpeg.org/download.html"
            )


def main() -> None:
    parser = argparse.ArgumentParser(
        description='Split an audio/video album file (or folder of albums) into individual tracks.',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )

    # --- Mode: single file ---
    parser.add_argument(
        'album_file', type=Path, nargs='?',
        help='Input album audio or video file (single-file mode).',
    )
    parser.add_argument(
        'timestamps_file', type=Path, nargs='?',
        help='Timestamps file in YouTube style (single-file mode).',
    )

    # --- Mode: folder ---
    parser.add_argument(
        '-i', '--input-dir', type=Path, default=None,
        help=(
            'Folder mode: directory containing album files. Each album must have '
            'a same-named .txt timestamps file alongside it '
            '(e.g. "album.flac" + "album.txt").'
        ),
    )
    parser.add_argument(
        '-o', '--output-dir', type=Path, default=None,
        help=(
            'Where to write output tracks. '
            'Single-file mode default: a subfolder named after the album file. '
            'Folder mode default: a subfolder named "tracks" inside --input-dir. '
            'Each album gets its own subdirectory.'
        ),
    )

    # --- Shared options ---
    parser.add_argument(
        '--lossless', action='store_true',
        help='Stream-copy audio without re-encoding (lossless, fast). '
             'Output extension will match the input container.',
    )
    parser.add_argument(
        '--bitrate', default='320k',
        help='MP3 bitrate (default: 320k). Ignored when --lossless is set.',
    )
    parser.add_argument(
        '-n', '--numbering', action='store_true',
        help='Prefix output filenames with the track number (e.g. "01 - Name.mp3").',
    )
    parser.add_argument(
        '--refine', action='store_true',
        help=(
            'Analyse the audio around each timestamp to find the exact silence '
            'or fade point between tracks, correcting for inaccurate timestamps.'
        ),
    )
    parser.add_argument(
        '--refine-window', type=float, default=3.0, metavar='SECONDS',
        help='Search window in seconds on each side of a timestamp when refining (default: 3.0).',
    )

    args = parser.parse_args()

    # --- Validate mode ---
    folder_mode = args.input_dir is not None
    single_mode = args.album_file is not None

    if folder_mode and single_mode:
        parser.error("Use either --input-dir (folder mode) or positional arguments (single-file mode), not both.")

    if not folder_mode and not single_mode:
        parser.print_help()
        sys.exit(1)

    check_tools()

    # -----------------------------------------------------------------------
    # Folder mode
    # -----------------------------------------------------------------------
    if folder_mode:
        if not args.input_dir.is_dir():
            raise SystemExit(f"Error: --input-dir is not a directory: '{args.input_dir}'")

        output_root = args.output_dir or (args.input_dir / 'tracks')
        print(f"Folder mode: scanning '{args.input_dir}' ...")

        pairs = find_pairs(args.input_dir)
        if not pairs:
            raise SystemExit("Error: no paired album+timestamps files found in the input directory.")

        print(f"Found {len(pairs)} album(s) to process.")

        failed = []
        for album_file, ts_file in pairs:
            album_out = output_root / album_file.stem
            ok = process_album(
                album_file=album_file,
                timestamps_file=ts_file,
                output_dir=album_out,
                lossless=args.lossless,
                bitrate=args.bitrate,
                numbering=args.numbering,
                refine=args.refine,
                refine_window=args.refine_window,
            )
            if not ok:
                failed.append(album_file.name)

        print(f"\n{'='*60}")
        print(f"Processed {len(pairs)} album(s). "
              f"{len(pairs) - len(failed)} succeeded, {len(failed)} failed.")
        if failed:
            print("Failed:")
            for name in failed:
                print(f"  - {name}")
            sys.exit(1)

    # -----------------------------------------------------------------------
    # Single-file mode
    # -----------------------------------------------------------------------
    else:
        if args.timestamps_file is None:
            parser.error("timestamps_file is required in single-file mode.")
        if not args.album_file.exists():
            raise SystemExit(f"Error: album file not found: '{args.album_file}'")
        if not args.timestamps_file.exists():
            raise SystemExit(f"Error: timestamps file not found: '{args.timestamps_file}'")

        output_dir = args.output_dir or (args.album_file.parent / args.album_file.stem)

        ok = process_album(
            album_file=args.album_file,
            timestamps_file=args.timestamps_file,
            output_dir=output_dir,
            lossless=args.lossless,
            bitrate=args.bitrate,
            numbering=args.numbering,
            refine=args.refine,
            refine_window=args.refine_window,
        )
        if not ok:
            sys.exit(1)


if __name__ == '__main__':
    main()
