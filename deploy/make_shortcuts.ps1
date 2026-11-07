param([string]$Root = "")
$ErrorActionPreference = "Stop"

if (-not $Root) { $Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path }
$deploy = Join-Path $Root "deploy"

# 启动脚本是中文名，这里按 ASCII 子串找，避免本文件编码问题
$bat = Get-ChildItem $deploy -Filter "*.bat" |
       Where-Object { $_.Name -like "*BookSync*" } |
       Select-Object -First 1
if (-not $bat) { Write-Error "没找到启动脚本（deploy\*BookSync*.bat）"; exit 1 }

$ws = New-Object -ComObject WScript.Shell

# 桌面：一个启动服务的快捷方式 + 一个直接打开管理端的网址
$desktop = [Environment]::GetFolderPath("Desktop")
$lnk = Join-Path $desktop "BookSync 启动.lnk"
$s = $ws.CreateShortcut($lnk)
$s.TargetPath = $bat.FullName
$s.WorkingDirectory = $Root
$s.IconLocation = "$env:SystemRoot\System32\shell32.dll,13"
$s.Description = "启动 BookSync 清点服务"
$s.Save()

$urlPath = Join-Path $desktop "BookSync 管理端.url"
"[InternetShortcut]`r`nURL=http://localhost:8000/`r`n" |
    Set-Content -Path $urlPath -Encoding ASCII

# 开机自启：放到当前用户的「启动」文件夹（不需要管理员）
$startup = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\Startup"
if (Test-Path $startup) {
    $auto = Join-Path $startup "BookSync 开机启动.lnk"
    $a = $ws.CreateShortcut($auto)
    $a.TargetPath = $bat.FullName
    $a.WorkingDirectory = $Root
    $a.IconLocation = "$env:SystemRoot\System32\shell32.dll,13"
    $a.Description = "BookSync 开机自动启动"
    $a.Save()
}

Write-Output "shortcuts ok"
