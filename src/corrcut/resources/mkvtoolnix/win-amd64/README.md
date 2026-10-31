Place bundled MKVToolNix binaries here (Windows x64).

Expected filenames:
- mkvmerge.exe
- mkvextract.exe (used for DVD/VobSub subtitle extraction)

These files are intentionally not committed to git. Include them in your release
artifact/installer so end users do not need a separate MKVToolNix install.

`scripts\setup-dev.ps1` downloads the pinned portable build and copies
`mkvmerge.exe` and `mkvextract.exe` here for a source checkout. The installer
downloads the same archive when this folder is empty.

Tip: Update `corrcut.config.MIN_MKVMERGE_VERSION` when you bump the
bundled MKVToolNix version.
