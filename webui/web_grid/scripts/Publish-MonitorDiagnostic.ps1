[CmdletBinding()]
param(
    [Parameter(Mandatory)]
    [ValidatePattern('^[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*$')]
    [string]$SourcePath,

    [Parameter(Mandatory)]
    [ValidateRange(1, 328)]
    [int]$Fps,

    [ValidateRange(1000, 25000)]
    [int]$BitrateKbps = 16000
)

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '../../..')).Path
$ffmpeg = (Get-Command ffmpeg.exe -CommandType Application -ErrorAction SilentlyContinue).Source
if (-not $ffmpeg) {
    $ffmpeg = (Get-ChildItem -LiteralPath (Join-Path $root '.venv/Lib/site-packages/imageio_ffmpeg/binaries') `
        -Filter 'ffmpeg-win-*.exe' -File -ErrorAction SilentlyContinue | Select-Object -First 1).FullName
}
if (-not $ffmpeg) {
    throw 'FFmpeg was not found. Provide an FFmpeg build with libx264 on PATH.'
}

$outputPath = "${SourcePath}-diagnostic"
$rtsp = 'rtsp://127.0.0.1:8554'
$bitrate = "${BitrateKbps}k"
$buffer = "$([int]($BitrateKbps / 2))k"
$ffmpegArgs = @(
    '-hide_banner', '-rtsp_transport', 'tcp', '-i', "$rtsp/$SourcePath"
    '-map', '0:v:0', '-vf', "fps=$Fps,scale=720:540"
    '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-preset', 'ultrafast', '-tune', 'zerolatency'
    '-profile:v', 'baseline', '-level:v', '4.2', '-bf', '0', '-g', "$Fps"
    '-b:v', $bitrate, '-minrate', $bitrate, '-maxrate', $bitrate, '-bufsize', $buffer
    '-x264-params', 'nal-hrd=cbr:scenecut=0'
    # Keep source RTP packets under MediaMTX's UDP payload limit.
    '-rtsp_transport', 'tcp', '-pkt_size', '1200', '-f', 'rtsp', "$rtsp/$outputPath"
)

Write-Host "Publishing 720x540 at $Fps fps, target $BitrateKbps kb/s. Press Ctrl+C to stop."
Write-Host "BCIMI_WEBGRID_LAN_WHEP_PATH=/media/$outputPath/whep"
& $ffmpeg @ffmpegArgs
exit $LASTEXITCODE
