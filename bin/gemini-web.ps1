<#
.SYNOPSIS
  用指定账号的独立浏览器 Profile 打开 Gemini 网页。
.PARAMETER Id
  profile 编号或别名
.PARAMETER Browser
  chrome 或 edge，默认 chrome
#>
[CmdletBinding()]
param(
  [Parameter(Mandatory = $true, Position = 0)][string]$Id,
  [ValidateSet('chrome', 'edge')][string]$Browser = 'chrome',
  [string]$Url = 'https://gemini.google.com/'
)
$ErrorActionPreference = 'Stop'
$Root = Join-Path $env:USERPROFILE '.gemini-profiles'
$reg = Get-Content -Raw -Encoding UTF8 (Join-Path $Root 'profiles.json') | ConvertFrom-Json
$acct = $null
foreach ($p in $reg.profiles) {
  if ($p.id -eq $Id -or $p.alias -eq $Id -or $p.email -eq $Id) { $acct = $p; break }
}
if (-not $acct) { Write-Error "未找到 profile: $Id"; exit 2 }

$userData = Join-Path (Join-Path $Root $acct.id) ("browser-$Browser")
New-Item -ItemType Directory -Force -Path $userData | Out-Null

$exe = if ($Browser -eq 'chrome') { 'C:\Program Files\Google\Chrome\Application\chrome.exe' }
       else { 'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe' }
if (-not (Test-Path $exe)) { Write-Error "浏览器不存在: $exe"; exit 3 }

Write-Host ("打开 {0} 网页，账号 {1}，Profile: {2}" -f $Browser, $acct.email, $userData) -ForegroundColor Cyan
& $exe "--user-data-dir=$userData" "--profile-directory=Default" $Url
