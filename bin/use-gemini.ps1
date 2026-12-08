<#
.SYNOPSIS
  切换 Gemini 账号（单账号顺序切换）。
.DESCRIPTION
  1) 调用 cockpit-tools WebSocket 切 OAuth 凭据与桌面 IDE 登录态
  2) 更新用户级环境变量（GEMINI_API_KEY 等），避免串号
  3) 用目录联接把 ~/.gemini/config 与 ~/.gemini/antigravity-cli 指向目标 profile
  4) 写 current.json 与 current.env（供 bash source 立即生效）
.PARAMETER Id
  profile 编号（1-5）或别名（ganesh/doudou/wenhou/zhishang/tangdou）
.PARAMETER NoSwitchCredential
  只切环境变量与目录，不调用 cockpit（凭据已在 cockpit UI 切好时用）
.EXAMPLE
  .\use-gemini.ps1 2
  .\use-gemini.ps1 doudou
#>
[CmdletBinding()]
param(
  [Parameter(Mandatory = $true, Position = 0)][string]$Id,
  [switch]$NoSwitchCredential
)

$ErrorActionPreference = 'Stop'
$Root = Join-Path $env:USERPROFILE '.gemini-profiles'
$RegPath = Join-Path $Root 'profiles.json'
$GeminiRoot = Join-Path $env:USERPROFILE '.gemini'

$reg = Get-Content -Raw -Encoding UTF8 $RegPath | ConvertFrom-Json
$acct = $null
foreach ($p in $reg.profiles) {
  if ($p.id -eq $Id -or $p.alias -eq $Id -or $p.email -eq $Id) { $acct = $p; break }
}
if (-not $acct) {
  Write-Error "未找到 profile: $Id。可用: $(($reg.profiles | ForEach-Object { "$($_.id)=$($_.alias)/$($_.email)" }) -join '; ')"
  exit 2
}

Write-Host ("== 切换到账号 {0}: {1} ({2}) ==" -f $acct.id, $acct.alias, $acct.email) -ForegroundColor Cyan

# ---- 1) 切 OAuth 凭据（cockpit）----
if (-not $NoSwitchCredential) {
  $py = Join-Path $Root 'bin\cockpit_switch.py'
$pyExe = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $pyExe) { $pyExe = (Get-Command python3 -ErrorAction SilentlyContinue).Source }
if (-not $pyExe) { throw "找不到 python，请先安装 Python 3 并加入 PATH" }
  $argList = @($py, $acct.cockpit_account_id)
  $out = & $pyExe $argList 2>&1
  $code = $LASTEXITCODE
  Write-Host $out
  if ($code -ne 0) {
    Write-Error "cockpit 切号失败（退出码 $code）。可加 -NoSwitchCredential 仅切环境变量与目录。"
    exit 3
  }
}

# ---- 2) 准备目标 profile 的目录 ----
$acctDir = Join-Path $Root $acct.id
$targetConfig = Join-Path $acctDir 'gemini-config'
$targetAgy = Join-Path $acctDir 'agy-home'
New-Item -ItemType Directory -Force -Path $targetConfig | Out-Null
New-Item -ItemType Directory -Force -Path $targetAgy | Out-Null

$backupRoot = Get-ChildItem -Directory -Path $Root -Filter '_backup_*' | Sort-Object Name -Descending | Select-Object -First 1
if (-not $backupRoot) { throw "找不到原始配置备份目录，已中止以保护现有配置" }
$seedConfig = Join-Path $backupRoot.FullName 'config'
$seedAgy = Join-Path $backupRoot.FullName 'antigravity-cli'

# 首次使用该 profile 时，从备份播种一份基础配置；已有内容则保留
if (-not (Get-ChildItem -Force $targetConfig -ErrorAction SilentlyContinue)) {
  Copy-Item -Path (Join-Path $seedConfig '*') -Destination $targetConfig -Recurse -Force -ErrorAction SilentlyContinue
}
if (-not (Get-ChildItem -Force $targetAgy -ErrorAction SilentlyContinue)) {
  Copy-Item -Path (Join-Path $seedAgy '*') -Destination $targetAgy -Recurse -Force -ErrorAction SilentlyContinue
}

# ---- 3) 重建目录联接 ----
# 首次运行：把真实目录整个移入对应 profile（保留原样），原位置让位给联接。
# 之后：LinkPath 只会是联接，删除联接本身（不碰目标内容）再重建。
function Initialize-RealDir {
  param([string]$LinkPath, [string]$HomeDir, [string]$SubDir)
  $item = Get-Item -LiteralPath $LinkPath -Force
  if ($item.LinkType -eq 'Junction' -or $item.Attributes -band [IO.FileAttributes]::ReparsePoint) { return $false }
  # 真实目录：搬到 profile 的子目录里原样保存，避免任何数据丢失
  $dest = Join-Path $HomeDir $SubDir
  if (Get-ChildItem -Force $dest -ErrorAction SilentlyContinue) {
    throw "$LinkPath 是真实目录且目标 $dest 非空，无法安全迁移。请人工处理。"
  }
  # 确保目标父目录存在（Remove-Item 之后 dest 可能已被清理）
  New-Item -ItemType Directory -Force -Path $HomeDir | Out-Null
  Move-Item -LiteralPath $LinkPath -Destination $dest -Force
  Write-Host ("  首次迁移: {0} -> {1}" -f $LinkPath, $dest) -ForegroundColor DarkGray
  return $true
}

function Set-DirJunction {
  param([string]$LinkPath, [string]$TargetPath, [string]$HomeDir, [string]$SubDir)
  $rawDir = $false
  if (Test-Path -LiteralPath $LinkPath) {
    $rawDir = Initialize-RealDir -LinkPath $LinkPath -HomeDir $HomeDir -SubDir $SubDir
    if (-not $rawDir) {
      $item = Get-Item -LiteralPath $LinkPath -Force
      if ($item.LinkType -eq 'Junction' -or $item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
        & cmd /c rmdir "$LinkPath" 2>&1 | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "删除旧联接失败: $LinkPath（可能有程序占用）" }
      } else { throw "无法处理的目录状态: $LinkPath" }
    }
  }
  & cmd /c mklink /J "$LinkPath" "$TargetPath" 2>&1 | Out-Null
  if ($LASTEXITCODE -ne 0) { throw "创建联接失败: $LinkPath -> $TargetPath" }
  Write-Host ("  目录联接: {0} -> {1}" -f $LinkPath, $TargetPath) -ForegroundColor DarkGray
}

Set-DirJunction -LinkPath (Join-Path $GeminiRoot 'config') -TargetPath $targetConfig -HomeDir (Join-Path $Root '1') -SubDir 'gemini-config-original'
Set-DirJunction -LinkPath (Join-Path $GeminiRoot 'antigravity-cli') -TargetPath $targetAgy -HomeDir (Join-Path $Root '1') -SubDir 'agy-home-original'

# ---- 4) 环境变量：绝不改用户级/系统级变量（用户要求原样保留）----
# 只生成 current.env 供 bash source、current-env.json 供启动器按需注入。
& $pyExe (Join-Path $Root 'bin\gen_env.py') $acct.id | Out-Null
if ($LASTEXITCODE -ne 0) { throw "生成 current.env 失败" }
Write-Host "  用户级 GEMINI_API_KEY 未改动（保持原样）" -ForegroundColor DarkGray

# ---- 5) 写当前状态 ----
$state = [ordered]@{
  id = $acct.id
  alias = $acct.alias
  email = $acct.email
  switched_at = (Get-Date).ToString('o')
  credential_switched = (-not $NoSwitchCredential)
}
$state | ConvertTo-Json -Depth 4 | Set-Content -Encoding UTF8 (Join-Path $Root 'current.json')

$reg.current = $acct.id
$reg | ConvertTo-Json -Depth 8 | Set-Content -Encoding UTF8 $RegPath

Write-Host "`n完成。新开的终端/IDE 将使用账号 $($acct.email)。" -ForegroundColor Green
Write-Host "当前已开的 Git Bash 可执行: source ~/.gemini-profiles/current.env" -ForegroundColor Yellow
