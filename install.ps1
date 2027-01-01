<#
Sets ATLAS up on this PC. It first says what it will do and how much it downloads, and asks once.

    powershell -ExecutionPolicy Bypass -File install.ps1          set it up
    powershell -ExecutionPolicy Bypass -File install.ps1 -Check   only look, change nothing
    ... -Yes                                                      don't ask

It can be run again at any time: what's there already is left alone.
#>
param([switch]$Check, [switch]$Yes)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"  # Windows PowerShell downloads many times slower with its progress bar
Set-Location $PSScriptRoot
$voice = Join-Path $HOME ".atlas\voice"
$kokoro = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0"

# name, megabytes, where from, and the fingerprint the file must have
$files = @(
    @("kokoro-v1.0.onnx", 325, "$kokoro/kokoro-v1.0.onnx", "7d5df8ecf7d4b1878015a32686053fd0eebe2bc377234608764cc0ef3636a6c5"),
    @("voices-v1.0.bin", 28, "$kokoro/voices-v1.0.bin", "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d"),
    @("voxceleb_resnet34_LM.onnx", 27, "https://huggingface.co/Wespeaker/wespeaker-voxceleb-resnet34-LM/resolve/main/voxceleb_resnet34_LM.onnx", "7bb2f06e9df17cdf1ef14ee8a15ab08ed28e8d0ef5054ee135741560df2ec068")
)

function Test-Tool($name) { [bool](Get-Command $name -ErrorAction SilentlyContinue) }
function Test-Voice($f) {
    $at = Join-Path $voice $f[0]
    (Test-Path $at) -and (Get-FileHash $at -Algorithm SHA256).Hash -eq $f[3]
}
function Invoke-Step($what, $do) {
    Write-Host "-> $what"
    $global:LASTEXITCODE = 0
    & $do
    if ($LASTEXITCODE) { throw "$what didn't work (code $LASTEXITCODE). Nothing else was changed; run this again to go on." }
}

# -- look --------------------------------------------------------------------------------------
$stop, $warn, $todo = @(), @(), @()
$mb = 0
if (-not [Environment]::Is64BitOperatingSystem) { $stop += "ATLAS needs 64-bit Windows." }
if (-not (Test-Tool uv)) { $stop += "uv is missing. Get it from https://docs.astral.sh/uv/ and run this again." }
if (-not (Test-Tool ollama)) { $stop += "Ollama is missing. Get it from https://ollama.com/download and run this again." }

$card = if (Test-Tool nvidia-smi) { (nvidia-smi --query-gpu=name,memory.total --format=csv,noheader,nounits | Select-Object -First 1) -split ", " }
if (-not $card) { $warn += "No NVIDIA graphics card found. ATLAS then runs on the processor, and every answer takes much longer." }
elseif ([int]$card[1] -lt 7500) { $warn += "$($card[0]) has $([math]::Round($card[1] / 1024)) GB of its own memory. He was built for 8 GB, so he will be slower here." }
$ram = [math]::Round((Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory / 1GB)
if ($ram -lt 15) { $warn += "This PC has $ram GB of memory. He was built for 16 GB." }
if (-not (Test-Path "${env:ProgramFiles}\Google\Chrome\Application\chrome.exe") -and -not (Test-Path "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe")) { $warn += "Neither Chrome nor Edge is where they usually are. His window opens in one of them." }

if (-not (Test-Path ".venv\Scripts\atlas.exe")) { $todo += "his Python packages (3.7 GB on disk)"; $mb += 3700 }
$model = "qwen3.5:4b"
$has = $false
if (Test-Tool ollama) {
    $ErrorActionPreference = "Continue"  # it writes to the error stream while it starts
    $has = [bool](ollama list 2>$null | Select-String -SimpleMatch $model)
    $ErrorActionPreference = "Stop"
}
if (-not $has) { $todo += "his language model $model (3.4 GB)"; $mb += 3400 }
$missing = @($files | Where-Object { -not (Test-Voice $_) })
foreach ($f in $missing) { $todo += "the voice file $($f[0]) ($($f[1]) MB)"; $mb += $f[1] }
$link = Join-Path ([Environment]::GetFolderPath("Desktop")) "ATLAS.lnk"
if (-not (Test-Path $link)) { $todo += "a shortcut on your desktop" }
$free = [math]::Round((Get-PSDrive $PSScriptRoot.Substring(0, 1)).Free / 1GB)
if ($mb / 1000 + 3 -gt $free) { $stop += "There's $free GB free on this drive, and this needs about $([math]::Ceiling($mb / 1000 + 3))." }

Write-Host "ATLAS setup"
Write-Host ""
if ($card) { Write-Host "Graphics card: $($card[0])" }
foreach ($w in $warn) { Write-Host "Note: $w" }
foreach ($s in $stop) { Write-Host "Stop: $s" }
if ($todo) { Write-Host "Still to do:"; foreach ($t in $todo) { Write-Host "  - $t" } }
else { Write-Host "Everything is here already. Double-click ATLAS on your desktop." }
if ($stop) { exit 1 }
if ($Check -or -not $todo) { exit 0 }

Write-Host ""
Write-Host "The first start also downloads his speech models (about 1 GB)."
if (-not $Yes -and (Read-Host "Go ahead? (y/n)") -notmatch "^\s*y") { Write-Host "Nothing was changed."; exit 0 }

# -- do ----------------------------------------------------------------------------------------
if (-not (Test-Path ".venv\Scripts\atlas.exe")) { Invoke-Step "Python packages" { uv sync --frozen } }
if (-not $has) { Invoke-Step "Language model" { ollama pull $model } }
New-Item -ItemType Directory -Force $voice | Out-Null
foreach ($f in $missing) {
    $at = Join-Path $voice $f[0]
    Invoke-Step "Voice file $($f[0])" { curl.exe -L --fail --silent --show-error -o "$at.part" $f[2] }
    if ((Get-FileHash "$at.part" -Algorithm SHA256).Hash -ne $f[3]) { Remove-Item "$at.part"; throw "$($f[0]) isn't the file it should be, so it was thrown away. Try again later." }
    Move-Item -Force "$at.part" $at
}
if (-not (Test-Path $link)) {
    $s = (New-Object -ComObject WScript.Shell).CreateShortcut($link)
    $s.TargetPath = Join-Path $PSScriptRoot "Start ATLAS.cmd"
    $s.WorkingDirectory = $PSScriptRoot
    $s.WindowStyle = 7
    $s.Save()
}
Invoke-Step "A check of his logic" { & ".venv\Scripts\atlas.exe" --selftest | Select-Object -Last 1 }
Write-Host ""
Write-Host "Done. Double-click ATLAS on your desktop. The first start takes a few minutes."
