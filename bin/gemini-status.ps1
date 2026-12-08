<#
.SYNOPSIS
  查看当前 Gemini 账号隔离状态。
#>
$ErrorActionPreference = 'Stop'
$Root = Join-Path $env:USERPROFILE '.gemini-profiles'
$reg = Get-Content -Raw -Encoding UTF8 (Join-Path $Root 'profiles.json') | ConvertFrom-Json
$statePath = Join-Path $Root 'current.json'
$state = if (Test-Path $statePath) { Get-Content -Raw -Encoding UTF8 $statePath | ConvertFrom-Json } else { $null }

Write-Host "== Gemini 账号隔离状态 ==" -ForegroundColor Cyan
Write-Host ("注册表当前账号: {0}" -f $reg.current)
if ($state) {
  Write-Host ("最近切换: {0} -> {1} ({2})" -f $state.id, $state.alias, $state.email)
  Write-Host ("切换时间: {0}" -f $state.switched_at)
  Write-Host ("凭据已切: {0}" -f $state.credential_switched)
}

Write-Host "`n-- 账号列表 --" -ForegroundColor Cyan
foreach ($p in $reg.profiles) {
  $mark = if ($p.id -eq $reg.current) { '*' } else { ' ' }
  $hasKey = if ([string]::IsNullOrWhiteSpace($p.env.GEMINI_API_KEY)) { '无 API Key' } else { '有 API Key' }
  Write-Host (" {0} {1}. {2,-12} {3,-32} {4}" -f $mark, $p.id, $p.alias, $p.email, $hasKey)
}

Write-Host "`n-- 环境变量（当前 profile 隔离视图；用户级变量不在本工具管理范围）--" -ForegroundColor Cyan
$envPath = Join-Path $Root 'current-env.json'
if (Test-Path $envPath) {
  $cv = Get-Content -Raw -Encoding UTF8 $envPath | ConvertFrom-Json
  foreach ($kv in $cv.env.PSObject.Properties) {
    $val = [string]$kv.Value
    if ([string]::IsNullOrWhiteSpace($val)) { Write-Host ("{0} = (未设置)" -f $kv.Name) }
    else { Write-Host ("{0} = {1}..." -f $kv.Name, $val.Substring(0, [Math]::Min(8, $val.Length))) }
  }
} else { Write-Host "(尚未生成 current-env.json，先执行一次 use-gemini.ps1)" -ForegroundColor Yellow }

Write-Host "`n-- cockpit 当前账号 --" -ForegroundColor Cyan
$cur = Get-Content -Raw -Encoding UTF8 (Join-Path $env:USERPROFILE '.cockpit_tools\current_account.json') | ConvertFrom-Json
Write-Host $cur.email

Write-Host "`n-- 目录联接 --" -ForegroundColor Cyan
foreach ($d in @('config', 'antigravity-cli')) {
  $p = Join-Path $env:USERPROFILE ".gemini\$d"
  $i = Get-Item -LiteralPath $p -Force
  if ($i.LinkType -eq 'Junction') {
    $target = (@($i.Target) -join ', ')
    Write-Host ("{0} -> {1}" -f $d, $target)
  } else { Write-Host ("{0} = 真实目录（未隔离）" -f $d) -ForegroundColor Yellow }
}
