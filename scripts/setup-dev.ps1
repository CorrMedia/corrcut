# Put a git clone in shape to run CorrCUT from source.
# Downloads the pinned FFmpeg and MKVToolNix builds into the resource folders
# when those executables are missing, then installs the Python environment.
# People who install CorrCUT-Setup.exe already have the tools inside the app.

[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
. (Join-Path $PSScriptRoot "pinned-tools.ps1")

$Cache = Join-Path $Root "dist\cache"
$FfmpegDest = Join-Path $Root "src\corrcut\resources\ffmpeg\win-amd64"
$MkvDest = Join-Path $Root "src\corrcut\resources\mkvtoolnix\win-amd64"

function Save-Url {
    param([string]$Url, [string]$Dest)
    Write-Host "Downloading $Url"
    New-Item -ItemType Directory -Force -Path (Split-Path $Dest) | Out-Null
    $partial = "$Dest.partial"
    if (Test-Path $partial) {
        Remove-Item $partial -Force
    }
    & curl.exe -L --fail --retry 5 --retry-all-errors --retry-delay 2 -o $partial $Url
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $partial) -or (Get-Item $partial).Length -lt 1024) {
        throw "Download failed: $Url"
    }
    Move-Item -Path $partial -Destination $Dest -Force
}

function Get-SevenZip {
    foreach ($candidate in @(
            "$env:ProgramFiles\7-Zip\7z.exe",
            "${env:ProgramFiles(x86)}\7-Zip\7z.exe"
        )) {
        if ($candidate -and (Test-Path $candidate)) {
            return $candidate
        }
    }
    $zr = Join-Path $Cache "7zr.exe"
    if (-not (Test-Path $zr)) {
        Save-Url "https://www.7-zip.org/a/7zr.exe" $zr
    }
    return $zr
}

function Test-NamedFiles {
    param([string]$Dir, [string[]]$Names)
    foreach ($name in $Names) {
        if (-not (Test-Path (Join-Path $Dir $name))) {
            return $false
        }
    }
    return $true
}

function Copy-NamedFiles {
    param([string]$SourceDir, [string]$DestDir, [string[]]$Names)
    New-Item -ItemType Directory -Force -Path $DestDir | Out-Null
    foreach ($name in $Names) {
        $path = Join-Path $SourceDir $name
        if (-not (Test-Path $path)) {
            throw "Missing $path"
        }
        Copy-Item $path (Join-Path $DestDir $name) -Force
    }
}

$ffmpegNames = @("ffmpeg.exe", "ffprobe.exe")
if (Test-NamedFiles $FfmpegDest $ffmpegNames) {
    Write-Host "FFmpeg already present."
} else {
    $zip = Join-Path $Cache $FfmpegZipName
    if (-not (Test-Path $zip)) {
        Save-Url $FfmpegUrl $zip
    }
    $extracted = Join-Path $Cache "ffmpeg-extracted"
    if (Test-Path $extracted) {
        Remove-Item $extracted -Recurse -Force
    }
    Expand-Archive -Path $zip -DestinationPath $extracted
    $found = Get-ChildItem $extracted -Recurse -Filter "ffmpeg.exe" | Select-Object -First 1
    if (-not $found) {
        throw "ffmpeg.exe was not in $FfmpegUrl"
    }
    Copy-NamedFiles $found.DirectoryName $FfmpegDest $ffmpegNames
    Write-Host "Installed FFmpeg into $FfmpegDest"
}

$mkvNames = @("mkvmerge.exe", "mkvextract.exe")
if (Test-NamedFiles $MkvDest $mkvNames) {
    Write-Host "MKVToolNix already present."
} else {
    $archive = Join-Path $Cache "mkvtoolnix.7z"
    if (-not (Test-Path $archive)) {
        Save-Url $MkvUrl $archive
    }
    $extracted = Join-Path $Cache "mkvtoolnix-extracted"
    if (Test-Path $extracted) {
        Remove-Item $extracted -Recurse -Force
    }
    New-Item -ItemType Directory -Force -Path $extracted | Out-Null
    & (Get-SevenZip) "x" $archive "-o$extracted" "-y" | Out-Host
    if ($LASTEXITCODE -ne 0) {
        throw "Could not extract $MkvUrl"
    }
    $found = Get-ChildItem $extracted -Recurse -Filter "mkvmerge.exe" | Select-Object -First 1
    if (-not $found) {
        throw "mkvmerge.exe was not in $MkvUrl"
    }
    Copy-NamedFiles $found.DirectoryName $MkvDest $mkvNames
    Write-Host "Installed MKVToolNix into $MkvDest"
}

& (Join-Path $PSScriptRoot "install-ocr.ps1")

$python = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    throw "Expected the dev environment at $python"
}
Write-Host "Installing editor, preview, AI, picture, OCR, and test dependencies..."
& $python -m pip install -e ".[dev,preview,ai,picture,ocr]"
if ($LASTEXITCODE -ne 0) {
    throw "pip install of .[dev,preview,ai,picture,ocr] failed"
}

Write-Host "Checking bundled tools..."
& $python -m corrcut --check-tools
if ($LASTEXITCODE -ne 0) {
    throw "Bundled tool check failed. FFmpeg and MKVToolNix must be the copies under src\corrcut\resources."
}

Write-Host ""
Write-Host "Ready. Launch with:"
Write-Host "  .\.venv\Scripts\python.exe -m corrcut"
