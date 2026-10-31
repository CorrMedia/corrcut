Place bundled FFmpeg binaries here (Windows x64).

Expected filenames:
- ffmpeg.exe
- ffprobe.exe

These files are intentionally not committed to git. Include them in your release
artifact/installer so end users do not need a separate FFmpeg install.

`scripts\setup-dev.ps1` downloads the pinned build into this folder for a
source checkout. The installer downloads the same zip when this folder is empty.
The URL is `$FfmpegUrl` in `scripts/pinned-tools.ps1`. Update
`corrcut.config.MIN_FFMPEG_VERSION` / `MIN_FFPROBE_VERSION` when you
bump that pin.

