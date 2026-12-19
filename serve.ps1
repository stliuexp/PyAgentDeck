# Starts llama-server for Qwen4-35B-A3B (Q4_K_M) on this machine and keeps it in the foreground.
#   powershell -ExecutionPolicy Bypass -File serve.ps1 [-Build b12986] [-Ctx 98304] [-Port 9931] [-NoMtp]
#                               [-KvType q8_0] [-KvCpu] [-ExtraArgs '-ctk q8_0'] [-LogVerbose] [-PrintCommand]
#
# -PrintCommand prints the executable and every argument as one line of JSON and exits, for
# programs that want to run exactly this server themselves (gui\llama_tools.py does).
# -KvType q8_0 stores the KV cache in 8 bit instead of 16 bit.  It halves the part of the memory
# that grows with the context, which is what makes contexts above ~256K fit on this machine
# (see TUTORIAL.md for the measured numbers).
# -KvCpu (-nkvo) keeps the KV cache in system memory instead of GPU memory.  It makes long
# contexts fit, but the CPU then also computes the attention over them: measured 4 tokens/s
# on this machine, against about 70 with the cache on the GPU.
#
# The model settings follow NVIDIA's RTX Spark recipe for this model (96K context, MTP speculative
# decoding with n = 2, batch 4096 / ubatch 2048).  What differs from the recipe, and why:
#   - model and projector are local files instead of Hugging Face downloads: huggingface.co is
#     not reachable from this network and the repository the recipe names no longer exists
#   - the 14 GB n-gram table (per_layer_token_embd) stays on the host and is read from disk on
#     demand (--lazy-mode, -ot); everything else lives in GPU memory
#   - no --n-predict 256: it would cut every answer at 256 tokens unless the client asks for more
# models\ holds NTFS hard links to the Ollama blobs of qwen4:latest, so no disk is used twice.
param(
  [string]$Build = 'b12986',
  [int]$Ctx = 98304,
  [int]$Port = 9931,
  [switch]$NoMtp,
  [ValidateSet('f16', 'q8_0', 'q4_0')]
  [string]$KvType = 'f16',
  [switch]$KvCpu,
  [string]$ExtraArgs = '',
  [switch]$LogVerbose,
  [switch]$PrintCommand
)

$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot

$exe    = Join-Path $root "llama-cuda\$Build\llama-server.exe"
$model  = Join-Path $root 'models\Qwen4-35B-A3B-Q4_K_M.gguf'
$mmproj = Join-Path $root 'models\mmproj-Qwen4-35B-A3B-BF16.gguf'
foreach ($file in $exe, $model, $mmproj) {
  if (-not (Test-Path -LiteralPath $file)) { throw "Missing: $file" }
}

$spec = if ($NoMtp) { @() } else { @('--spec-type', 'draft-mtp', '--spec-draft-n-max', '2', '--spec-draft-backend-sampling') }
$extra = @($ExtraArgs -split '\s+' | Where-Object { $_ })
if ($KvType -ne 'f16') { $extra += @('-ctk', $KvType, '-ctv', $KvType, '-ctkd', $KvType, '-ctvd', $KvType) }
if ($KvCpu) { $extra += '-nkvo' }
if ($LogVerbose) { $extra += '-v' }

$serverArgs = @(
  '-m', $model,
  '--alias', 'qwen4-35b-a3b',
  '--mmproj', $mmproj,
  '--host', '127.0.0.1',
  '--port', "$Port",
  '--batch-size', '4096',
  '--ubatch-size', '2048',
  '--ctx-size', "$Ctx",
  '--parallel', '1',
  '-ngl', '999',
  '-fit', 'off',
  '--load-mode', 'mmap',
  '--lazy-mode', 'on',
  '-ot', 'per_layer_token_embd=CPU',
  '--temp', '1',
  '--top-p', '0.95',
  '--top-k', '20',
  '--min-p', '0',
  '--presence-penalty', '0',
  '--repeat-penalty', '1'
) + $spec + $extra

if ($PrintCommand) {
  [Console]::OutputEncoding = [System.Text.Encoding]::UTF8   # the paths may hold characters outside ASCII
  @{ exe = $exe; args = $serverArgs } | ConvertTo-Json -Compress
  return
}

& $exe @serverArgs
