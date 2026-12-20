# 快捷方式包含本机绝对路径。移动仓库后再次运行 run.cmd shortcut 即可更新。
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\pythonw.exe'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    $python = (Get-Command pythonw.exe -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
}
$entry = Join-Path $root 'src\harmonica.py'
$icon = Join-Path $root 'src\web\static\harmonica.ico'
foreach ($file in @($entry, $icon)) {
    if (-not (Test-Path -LiteralPath $file -PathType Leaf)) {
        throw "文件不存在 $file"
    }
}
$path = Join-Path $root '口琴工作台.lnk'
$shell = New-Object -ComObject WScript.Shell
$link = $shell.CreateShortcut($path)
$link.TargetPath = $python
$link.Arguments = '"' + $entry + '"'
$link.WorkingDirectory = $root
$link.IconLocation = "$icon,0"
$link.Description = '口琴工作台 · Harmonica Studio · 制谱、练习、录音与视频导出'
$link.WindowStyle = 1
$link.Save()
Write-Output "已创建快捷方式 $path"
