# music-cutter

Split an audio or video album file into individual tracks using YouTube-style timestamps.

Requires [FFmpeg](https://ffmpeg.org/download.html) (`ffmpeg` and `ffprobe`) on your PATH.

## Usage

### Single-file mode

```
python music_cutter.py <album_file> <timestamps_file> [options]
```

### Folder mode

Process every album in a directory. Each audio/video file must have a matching `.txt` timestamps file with the same name alongside it (e.g. `album.flac` + `album.txt`).

```
python music_cutter.py --input-dir <dir> --output-dir <dir> [options]
```

## Timestamps file format

YouTube-style — both `MM:SS Name` and `MM:SS - Name` separators are supported. Lines starting with `#` are ignored.

```
0:00 Elegy of Emptiness
3:13 - Beneath the Clouds
7:45 fantasy keys - Teldrassil - piano
1:02:34 - Credits Suite
```

See [example_timestamps.txt](example_timestamps.txt) for a full example.

## Options

| Flag | Description |
|------|-------------|
| `--lossless` | Stream-copy audio without re-encoding. Output extension matches the input container. |
| `--bitrate` | MP3 bitrate when encoding (default: `320k`). Ignored with `--lossless`. |
| `-n`, `--numbering` | Prefix filenames with the track number, e.g. `01 - Name.mp3`. |
| `--refine` | Detect the exact silence/fade between tracks and auto-correct inaccurate timestamps. |
| `--refine-window SECONDS` | Search window in seconds on each side of a timestamp when refining (default: `3.0`). |
| `-i`, `--input-dir` | Folder mode: directory containing albums. |
| `-o`, `--output-dir` | Output directory. Defaults to a subfolder named after the album. |

## Examples

Extract tracks as MP3 at 320 kbps with track number prefixes:

```
python music_cutter.py "Dark Side of the Moon.flac" timestamps.txt -n
```

Lossless copy, auto-refining timestamps:

```
python music_cutter.py album.flac timestamps.txt --lossless --refine
```

Batch-process a whole folder:

```
python music_cutter.py --input-dir ./albums --output-dir ./tracks
```
