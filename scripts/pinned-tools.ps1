# Pinned FFmpeg and MKVToolNix downloads shared by the installer build and
# scripts/setup-dev.ps1. Dot-source this file; it only sets variables.

# Last BtbN autobuild of September 2026 (kept for two years). Not the floating "latest" tag.
$FfmpegTag = "autobuild-2026-09-30-13-08"
$FfmpegZipName = "ffmpeg-n8.1.3-9-g29e619e767-win64-gpl-8.1.zip"
$FfmpegUrl = "https://github.com/BtbN/FFmpeg-Builds/releases/download/$FfmpegTag/$FfmpegZipName"
$MkvVersion = "86.0"
$MkvUrl = "https://mkvtoolnix.download/windows/releases/$MkvVersion/mkvtoolnix-64-bit-$MkvVersion.7z"
