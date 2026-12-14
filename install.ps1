# AI 第二大脑 · 安装（Windows PowerShell）
#   一行装：irm https://raw.githubusercontent.com/CityC196/ai-second-brain/main/install.ps1 | iex
#   已经下载了仓库：powershell -ExecutionPolicy Bypass -File install.ps1 [目标文件夹]
# 只做三件事：装 uv、把模板复制成你的知识库（已有的文件不覆盖）、检查一遍这台电脑。
# 个性化由你的 AI 带着做：用它打开知识库文件夹，说「开始安装」。
param([string]$Target = "$HOME\第二大脑")
$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$env:PYTHONUTF8 = "1"
$HomeDir = "$HOME\.ai-second-brain"
$Src = "$HomeDir\框架"
$Repos = @("https://github.com/CityC196/ai-second-brain.git")

# 1. uv：官方源装不上就走中科大镜像
$env:Path = "$HOME\.local\bin;$env:Path"
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
  Write-Host "装 uv …"
  try { irm https://astral.sh/uv/install.ps1 -TimeoutSec 30 | iex }
  catch {
    Write-Host "官方源连不上，改用国内镜像"
    $env:UV_DOWNLOAD_URL = "https://mirrors.ustc.edu.cn/github-release/astral-sh/uv/LatestRelease"
    irm https://mirrors.ustc.edu.cn/github-release/astral-sh/uv/LatestRelease/uv-installer.ps1 | iex
  }
  $env:Path = "$HOME\.local\bin;$env:Path"
}
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) { Write-Host "uv 没装上，照 https://docs.astral.sh/uv/ 手动装好再运行一次"; exit 1 }

# 2. 拿框架
$Here = if ($PSScriptRoot) { $PSScriptRoot } else { "" }
if ($Here -and (Test-Path "$Here\vault\_系统")) { $Frame = $Here }
else {
  New-Item -ItemType Directory -Force -Path $HomeDir | Out-Null
  if (Test-Path "$Src\.git") { git -C $Src pull -q --ff-only }
  else { foreach ($r in $Repos) { git clone -q --depth 1 $r $Src 2>$null; if ($LASTEXITCODE -eq 0) { break } } }
  if (-not (Test-Path "$Src\vault")) { Write-Host "拿不到框架：先手动下载仓库压缩包，解压后运行里面的 install.ps1"; exit 1 }
  $Frame = $Src
}

# 3. 复制模板：已有的文件一个都不覆盖
Write-Host "知识库放在：$Target"
New-Item -ItemType Directory -Force -Path $Target | Out-Null
robocopy "$Frame\vault" $Target /E /XC /XN /XO /XF .DS_Store /NFL /NDL /NJH /NJS /NP | Out-Null

# 4. 检查这台电脑
Set-Location $Target
uv run --python 3.12 _系统\工具\安装.py 检查

Write-Host ""
Write-Host "装好了第一步。接下来用你的 AI 工具打开这个文件夹："
Write-Host "    $Target"
Write-Host "然后对它说「开始安装」。它会问你几个问题，帮你配好录音转写、每天自动整理和审批台。"
Write-Host "（正在替用户安装的 AI：接着照仓库里 INSTALL.md 的第 2 步做，不用让用户自己打开。）"
