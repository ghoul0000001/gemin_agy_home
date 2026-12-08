<#
.SYNOPSIS
  以指定账号的隔离环境变量启动任意命令（进程级注入，不改用户级/系统级环境变量）。
.DESCRIPTION
  从 current-env.json 读取当前 profile 的 env，注入到子进程后执行。
  这样 GEMINI_API_KEY 只在目标进程内可见，用户级环境变量保持原样。
.PARAMETER Command
  要执行的命令，例如 "agy" 或 "python"
.PARAMETER Args
  命令参数数组
.EXAMPLE
  .\gemini-run.ps1 agy -p "hello"
  .\gemini-run.ps1 python my_script.py
#>
[CmdletBinding()]
param(
  [Parameter(Mandatory = $true, Position = 0)][string]$Command,
  [Parameter(Position = 1)][string[]]$Args
)
$ErrorActionPreference = 'Stop'
$Root = Join-Path $env:USERPROFILE '.gemini-profiles'
$envPath = Join-Path $Root 'current-env.json'
if (-not (Test-Path $envPath)) { throw "未找到 current-env.json，请先执行 use-gemini.ps1" }
$cv = Get-Content -Raw -Encoding UTF8 $envPath | ConvertFrom-Json

foreach ($kv in $cv.env.PSObject.Properties) {
  $v = [string]$kv.Value
  if ([string]::IsNullOrWhiteSpace($v)) { $v = $null }
  [Environment]::SetEnvironmentVariable($kv.Name, $v, 'Process')
}

Write-Host ("[gemini-run] 账号 {0}，注入 {1} 个变量，启动: {2}" -f $cv.email, $cv.env.PSObject.Properties.Count, $Command) -ForegroundColor Cyan
if ($Args) { & $Command @Args } else { & $Command }
exit $LASTEXITCODE
