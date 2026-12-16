param(
  [ValidateSet('qwen','chatgpt','clawcode','workbody','deepseek','qwen-code','claude-code','claudecode','workbuddy','grok','gork','grok-build','grok-ui','cc-switch','ccswitch','hunyuan','all')]
  [string]$Client = 'all',
  [string]$Python32 = $(if ($env:MULTISIM_MCP_WORKER_PYTHON) { $env:MULTISIM_MCP_WORKER_PYTHON } else { $env:MULTISIM_MCP_PYTHON }),
  [string]$Output = (Join-Path (Get-Location) 'generated-config'),
  [string]$FrontendPython,
  [switch]$Force,
  [switch]$OnDemand
)
$ErrorActionPreference = 'Stop'
if (-not $Python32) { throw 'Provide -Python32 pointing to a 32-bit Python with pywin32 and Multisim access.' }
$python = (Resolve-Path -LiteralPath $Python32).Path
$bits = & $python -c 'import ctypes; print(ctypes.sizeof(ctypes.c_void_p) * 8)'
if ($LASTEXITCODE -ne 0 -or $bits.Trim() -ne '32') { throw "Python32 must be 32-bit; detected $bits" }
$clients = if ($Client -eq 'all') { @('qwen','chatgpt','clawcode','workbody','deepseek','qwen-code','claude-code','workbuddy','grok','grok-ui','cc-switch','hunyuan') } else { @($Client) }
New-Item -ItemType Directory -Force -Path $Output | Out-Null
foreach ($name in $clients) {
  $ext = if ($name -in @('grok','gork','grok-build')) { 'toml' } else { 'json' }
  $target = Join-Path $Output "$name.$ext"
  $options = @()
  if ($FrontendPython) { $options += @('--python', (Resolve-Path -LiteralPath $FrontendPython).Path) }
  if ($Force) { $options += '--force' }
  if ($OnDemand) { $options += '--on-demand' }
  & $python (Join-Path $PSScriptRoot 'generate_agent_config.py') --client $name --python32 $python --output $target @options
  if ($LASTEXITCODE -ne 0) { throw "Failed to generate $name configuration" }
}
Write-Host "Generated MCP configurations in $((Resolve-Path $Output).Path)"
Write-Host 'Restart the selected Agent and run runtime_status before the first experiment.'
