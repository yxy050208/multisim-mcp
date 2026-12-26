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
$directory = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Output)
$options = @('--require-python32', '--client', $Client, '--python32', $python, '--output-dir', $directory)
if ($FrontendPython) { $options += @('--python', (Resolve-Path -LiteralPath $FrontendPython).Path) }
if ($Force) { $options += '--force' }
if ($OnDemand) { $options += '--on-demand' }
& $python -B (Join-Path $PSScriptRoot 'generate_agent_config.py') @options
if ($LASTEXITCODE -ne 0) { throw "Failed to generate $Client configuration" }
Write-Host 'Restart the selected Agent and run runtime_status before the first experiment.'
