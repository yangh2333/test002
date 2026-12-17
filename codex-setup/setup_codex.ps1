#Requires -Version 5.1
<#
.SYNOPSIS
    把 Codex CLI 配置为使用第三方 / 自建 OpenAI 兼容网关。

.DESCRIPTION
    交互式写入 %USERPROFILE%\.codex\config.toml（或 %CODEX_HOME%\config.toml），
    并把 API Key 保存为用户级环境变量，随后探测网关是否可用。

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\setup_codex.ps1
    powershell -ExecutionPolicy Bypass -File .\setup_codex.ps1 -BaseUrl https://api.example.com/v1 -Model gpt-5-codex -Test
#>
[CmdletBinding()]
param(
    [string]$BaseUrl,
    [string]$Model = "gpt-5-codex",
    [string]$ApiKey,
    [string]$EnvKey = "CODEX_GATEWAY_API_KEY",
    [string]$ProviderId = "gateway",
    [string]$ProviderName = "My Gateway",
    [switch]$Test,
    [switch]$SkipInstallCheck
)

$ErrorActionPreference = "Stop"

function Write-Step($title) {
    Write-Host ""
    Write-Host "== $title" -ForegroundColor Cyan
}

Write-Host "Codex CLI 第三方网关配置向导" -ForegroundColor White
Write-Host "目标文件：%USERPROFILE%\.codex\config.toml（或 %CODEX_HOME%\config.toml）" -ForegroundColor DarkGray

# ---------- 1. 收集参数 ----------
Write-Step "1/4 填写网关信息"

if (-not $BaseUrl) {
    $BaseUrl = Read-Host "Base URL（例如 https://api.example.com/v1）"
}
$BaseUrl = $BaseUrl.Trim().TrimEnd('/')
if ($BaseUrl -notmatch '^https?://') {
    throw "Base URL 必须以 http:// 或 https:// 开头"
}
if ($BaseUrl -notmatch '/v1$' -and $BaseUrl -notmatch 'openai$') {
    Write-Host "提示：多数网关的地址以 /v1 结尾，请确认 $BaseUrl 是否正确。" -ForegroundColor Yellow
}

if (-not $ApiKey) {
    $secure = Read-Host "API Key（输入时不显示）" -AsSecureString
    $ApiKey = [System.Runtime.InteropServices.Marshal]::PtrToStringAuto(
        [System.Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure))
}
if (-not $ApiKey) { throw "API Key 不能为空" }

$inputModel = Read-Host "模型 ID（回车使用默认值 $Model）"
if ($inputModel) { $Model = $inputModel.Trim() }

# ---------- 2. 检查 codex ----------
Write-Step "2/4 检查 Codex CLI"
if (Get-Command codex -ErrorAction SilentlyContinue) {
    Write-Host "已安装 codex。" -ForegroundColor Green
} elseif (-not $SkipInstallCheck) {
    Write-Host "未检测到 codex 命令。" -ForegroundColor Yellow
    $answer = Read-Host "是否现在安装？(y/N)"
    if ($answer -match '^[Yy]') {
        $mode = Read-Host "安装方式：1 = npm（需已安装 Node.js），2 = 官方安装脚本（默认）"
        if ($mode -eq "1") {
            npm install -g '@openai/codex'
        } else {
            irm https://chatgpt.com/codex/install.ps1 | iex
        }
        if (Get-Command codex -ErrorAction SilentlyContinue) {
            Write-Host "安装完成。" -ForegroundColor Green
        } else {
            Write-Host "安装后仍未找到 codex，可能需要重开终端。" -ForegroundColor Yellow
        }
    }
}

# ---------- 3. 写入配置 ----------
Write-Step "3/4 写入配置"

$codexHome = if ($env:CODEX_HOME) { $env:CODEX_HOME } else { Join-Path $env:USERPROFILE ".codex" }
New-Item -ItemType Directory -Force -Path $codexHome | Out-Null
$configPath = Join-Path $codexHome "config.toml"

if (Test-Path $configPath) {
    $backup = "$configPath.bak-" + (Get-Date -Format "yyyyMMdd-HHmmss")
    Copy-Item -Path $configPath -Destination $backup
    Write-Host "已备份原配置：$backup" -ForegroundColor DarkGray
}

$stamp = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
$toml = @"
# Codex CLI 配置（由 setup_codex.ps1 生成，$stamp）
# 换网关：改 base_url / env_key / model 即可

model = "$Model"
model_provider = "$ProviderId"
model_reasoning_effort = "medium"
approval_policy = "on-request"
sandbox_mode = "workspace-write"

[model_providers.$ProviderId]
name = "$ProviderName"
base_url = "$BaseUrl"
env_key = "$EnvKey"
wire_api = "responses"
request_max_retries = 4
stream_max_retries = 5
stream_idle_timeout_ms = 300000

[windows]
sandbox = "elevated"
"@

[System.IO.File]::WriteAllText($configPath, $toml, (New-Object System.Text.UTF8Encoding($false)))
Write-Host "配置已写入：$configPath" -ForegroundColor Green

# ---------- 4. 保存 Key 并探测 ----------
Write-Step "4/4 保存 API Key 并检测"

[Environment]::SetEnvironmentVariable($EnvKey, $ApiKey, "User")
Set-Item -Path "Env:$EnvKey" -Value $ApiKey
Write-Host "已写入用户环境变量 $EnvKey（新开的终端生效）。" -ForegroundColor Green

$headers = @{ Authorization = "Bearer $ApiKey" }
try {
    $resp = Invoke-RestMethod -Uri "$BaseUrl/models" -Headers $headers -TimeoutSec 20
    $ids = @()
    if ($resp.data) { $ids = @($resp.data | ForEach-Object { $_.id }) }
    Write-Host "网关可达（GET /models 成功）。" -ForegroundColor Green
    if ($ids.Count -gt 0) {
        if ($ids -contains $Model) {
            Write-Host "模型 $Model 在可用列表中。" -ForegroundColor Green
        } else {
            $sample = ($ids | Select-Object -First 6) -join ", "
            Write-Host "注意：列表中没有 $Model，请从这些里挑一个：$sample" -ForegroundColor Yellow
        }
    }
} catch {
    Write-Host "GET /models 探测失败（部分网关不提供该接口，可忽略）：$($_.Exception.Message)" -ForegroundColor Yellow
}

if ($Test) {
    Write-Host ""
    Write-Host "调用 codex exec 做一次真实请求..." -ForegroundColor Cyan
    try {
        codex exec --skip-git-repo-check "只回复 OK 两个字母"
    } catch {
        Write-Host "调用失败：$($_.Exception.Message)" -ForegroundColor Red
        Write-Host "排查：base_url 是否以 /v1 结尾、网关是否支持 /v1/responses、模型 ID 是否正确。" -ForegroundColor Yellow
    }
}

Write-Host ""
Write-Host "完成。验证方式：" -ForegroundColor White
Write-Host "  1) 重开一个终端（让 $EnvKey 生效）"
Write-Host "  2) 运行 codex，界面上应显示模型 $Model"
Write-Host "  3) 若仍要求登录，检查 config.toml 里的 model_provider 是否等于 $ProviderId"
