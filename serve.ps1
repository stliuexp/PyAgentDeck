# Local Qwen4 / Muse-Glimmer launcher for PyAgentDeck on this workstation.
#
# Keeps the upstream command-line contract used by gui\llama_tools.py:
#   -Build <name> -Ctx <tokens> -Port <port> -KvType f16|q8_0|q4_0
#   [-NoMtp] [-KvCpu] [-ExtraArgs "..."] [-LogVerbose] [-PrintCommand]
# plus the local extension -ModelProfile <id> (default qwen4-35b-a3b).
#
# Profiles (model files, build, alias) live in config\models.json. Two model
# families are runnable here:
#   qwen4-35b-a3b        original Qwen4-35B-A3B, llama.cpp b13368
#   muse-glimmer-bf16    Muse-Glimmer 1.5 30B abliterated Q4_K_M + mmproj BF16
#   muse-glimmer-q8_0    same text model + mmproj Q8_0, llama.cpp b13844
# The Qwen4 Ultra .strata entry is deliberately unavailable: STRA is a Strata
# container, not GGUF, so llama.cpp cannot load it.
#
# GPU split: for Ctx <= 131072 one GPU is used (fastest single-stream decode on
# the tested Qwen4 presets); Ctx > 131072 automatically uses both R9700 cards
# with layer split. Set QWEN4_SPLIT_MODE=single|layer|tensor to override.
#
# LAN access: the server binds 0.0.0.0 by default so another computer on the
# allowed LAN can reach http://<this-machine-LAN-IP>:8080. Restrict exposure
# with the Windows Firewall rules installed by setup-lan-firewall.ps1; set
# QWEN4_HOST=127.0.0.1 (or pass -ListenAddress 127.0.0.1) for loopback only.
# The server has no API key by default; do not expose it to untrusted networks.
param(
  [string]$Build = '',
  [int]$Ctx = 131072,
  [int]$Port = 8080,
  [switch]$NoMtp,
  [ValidateSet('f16', 'q8_0', 'q4_0')]
  [string]$KvType = 'q8_0',
  [switch]$KvCpu,
  [string]$ExtraArgs = '',
  [switch]$LogVerbose,
  [string]$ListenAddress = '',
  [string]$ModelProfile = 'qwen4-35b-a3b',
  [switch]$PrintCommand
)

$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$workspace = Split-Path -Parent $root
$resolvedListen = if ($ListenAddress) { $ListenAddress }
                  elseif ($env:QWEN4_HOST) { $env:QWEN4_HOST }
                  else { '0.0.0.0' }

$catalogPath = Join-Path $root 'config\models.json'
if (-not (Test-Path -LiteralPath $catalogPath)) { throw "Missing model catalog: $catalogPath" }
$catalog = Get-Content -LiteralPath $catalogPath -Raw -Encoding UTF8 | ConvertFrom-Json
$profile = @($catalog.profiles | Where-Object { $_.id -eq $ModelProfile }) | Select-Object -First 1
if (-not $profile) { throw "Unknown ModelProfile: $ModelProfile (see config\models.json)" }
if (-not $profile.available) {
  throw "ModelProfile '$ModelProfile' is not runnable with llama.cpp: $($profile.reason)"
}
$model = Join-Path $workspace ([string]$profile.model)
$mmproj = if ($profile.mmproj) { Join-Path $workspace ([string]$profile.mmproj) } else { '' }

# Qwen4 Ultra .strata is not GGUF: run it with the official Strata Terminal.
# PyAgentDeck still starts and polls one owned process; strata_service.py
# invokes `strata launch --no-tui`, then stays alive while /health answers.
if ($profile.family -eq 'strata') {
  $terminalRel = if ($profile.terminal) { [string]$profile.terminal } else { 'strata\terminal\current\bin\strata.cmd' }
  $strataTerminal = Join-Path $workspace $terminalRel
  $strataPython = Join-Path $workspace 'strata\terminal\current\python\python.exe'
  $wrapper = Join-Path $root 'scripts\strata_service.py'
  $modelDir = Split-Path -Parent $model
  foreach ($file in @($strataTerminal, $strataPython, $wrapper, $model, $mmproj)) {
    if (-not (Test-Path -LiteralPath $file)) { throw "Missing Strata component: $file" }
  }
  foreach ($companion in @(
      'Qwen4-35B-A3B-PLE-Q4.gguf', 'Qwen4-35B-A3B-Vision.strata',
      'Qwen4-35B-A3B-MTP.strata', 'Qwen4-35B-A3B-Loop.safetensors', 'tokenizer\tokenizer.json')) {
    $file = Join-Path $modelDir $companion
    if (-not (Test-Path -LiteralPath $file)) { throw "Missing Strata companion: $file" }
  }
  $access = if ($resolvedListen -in @('127.0.0.1', 'localhost', '::1')) { 'local' } else { 'lan' }
  $serverArgs = @(
    $wrapper,
    '--terminal', $strataTerminal,
    '--model-path', $model,
    '--context', "$Ctx",
    '--port', "$Port",
    '--access', $access,
    '--data-dir', (Join-Path $workspace 'strata'),
    '--components-dir', (Join-Path $workspace 'strata\components'),
    '--mtp', $(if ($NoMtp) { 'off' } else { 'on' }),
    '--vision', 'on',
    '--gpu', '0',
    '--custom-label', 'Qwen4-35B-A3B-Ultra'
  )
  if ($PrintCommand) {
    [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
    @{ exe = $strataPython; args = $serverArgs } | ConvertTo-Json -Compress
    return
  }
  & $strataPython @serverArgs
  return
}
if (-not $Build) { $Build = [string]$profile.build }

$exe = Join-Path $root "llama-cuda\$Build\llama-server.exe"
$filesToCheck = @($exe, $model)
if ($mmproj) { $filesToCheck += $mmproj }
foreach ($file in $filesToCheck) {
  if (-not (Test-Path -LiteralPath $file)) { throw "Missing: $file" }
}

$extra = @($ExtraArgs -split '\s+' | Where-Object { $_ })
if ($KvType -ne 'f16') {
  if ($profile.family -eq 'qwen4') {
    # Apply the selected cache precision to both the main KV cache and the MTP
    # draft cache, matching the upstream PyAgentDeck contract for Qwen4.
    $extra += @('-ctk', $KvType, '-ctv', $KvType, '-ctkd', $KvType, '-ctvd', $KvType)
  } else {
    # Muse-Glimmer has no Qwen4 draft-MTP cache here; only the main KV cache.
    $extra += @('-ctk', $KvType, '-ctv', $KvType)
  }
}
if ($KvCpu) { $extra += '-nkvo' }
if ($LogVerbose) { $extra += '-v' }

$splitMode = if ($env:QWEN4_SPLIT_MODE) { $env:QWEN4_SPLIT_MODE.ToLowerInvariant() }
             elseif ($Ctx -gt 131072) { 'layer' }
             else { 'single' }
switch ($splitMode) {
  'single' {
    $gpuArgs = @('--device', 'Vulkan0', '--split-mode', 'none', '--main-gpu', '0')
  }
  'layer' {
    $gpuArgs = @('--device', 'Vulkan0,Vulkan1', '--split-mode', 'layer', '--tensor-split', '1,1')
  }
  'tensor' {
    $gpuArgs = @('--device', 'Vulkan0,Vulkan1', '--split-mode', 'tensor', '--tensor-split', '1,1')
  }
  default { throw "Unsupported QWEN4_SPLIT_MODE: $splitMode (use single, layer or tensor)" }
}

if ($profile.family -eq 'qwen4') {
  # The upstream project treats 4096/2048 as its default batch pair. Keep those
  # defaults here, and let -ExtraArgs (sent by the GUI when the fields differ)
  # append later values. llama.cpp uses the last value for duplicate options.
  $serverArgs = @(
    '-m', $model,
    '--alias', [string]$profile.alias,
    '--mmproj', $mmproj,
    '--host', $resolvedListen,
    '--port', "$Port",
    '--batch-size', '4096',
    '--ubatch-size', '2048',
    '--ctx-size', "$Ctx",
    '--parallel', '1',
    '--flash-attn', 'on',
    '--load-mode', 'mmap',
    '--lazy-mode', 'on',
    '--override-tensor', 'per_layer_token_embd=CPU',
    '--jinja',
    '--temp', '1.0',
    '--top-p', '0.95',
    '--top-k', '20',
    '--min-p', '0.0',
    '--presence-penalty', '0.0'
  ) + $gpuArgs + @('--gpu-layers', '99', '--fit', 'off')
  if (-not $NoMtp) {
    $serverArgs += @('--spec-type', 'draft-mtp', '--spec-draft-n-max', '2')
  }
} elseif ($profile.family -eq 'muse-glimmer') {
  # Muse Glimmer 1.5: dense 30B text model + mmproj vision encoder.
  # Recommended sampling from the model card: temperature 1.0, top_p 0.95, top_k 64.
  # MTP checkbox and Qwen4 CPU-MoE setting do not apply to this model; DFlash-2
  # is an optional separate drafter not installed by this deployment.
  $serverArgs = @(
    '-m', $model,
    '--alias', [string]$profile.alias,
    '--mmproj', $mmproj,
    '--host', $resolvedListen,
    '--port', "$Port",
    '--batch-size', '4096',
    '--ubatch-size', '2048',
    '--ctx-size', "$Ctx",
    '--parallel', '1',
    '--flash-attn', 'on',
    '--jinja',
    '--temp', '1.0',
    '--top-p', '0.95',
    '--top-k', '64'
  ) + $gpuArgs + @('--gpu-layers', '99', '--fit', 'off')
} else {
  throw "Unsupported model family for ModelProfile '$ModelProfile': $($profile.family)"
}
$serverArgs += $extra

if ($PrintCommand) {
  [Console]::OutputEncoding = [System.Text.Encoding]::UTF8   # the paths may hold characters outside ASCII
  @{ exe = $exe; args = $serverArgs } | ConvertTo-Json -Compress
  return
}

& $exe @serverArgs
