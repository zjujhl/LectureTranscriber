# Removes what the installer put on the computer. Transcripts beside the videos stay.
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
[System.Windows.Forms.Application]::EnableVisualStyles()
$title = '课堂视频转文字'
$app = [char]0x201C + $title + [char]0x201D
$root = Split-Path -Parent $PSScriptRoot
function Ask($text, $buttons, $icon) { [System.Windows.Forms.MessageBox]::Show($text, $title, $buttons, $icon) }

if (-not (Test-Path -LiteralPath (Join-Path $PSScriptRoot 'installer-marker.txt'))) {
  [void](Ask "这个文件夹不是用安装包装的，不能这样卸载：`n$root" 'OK' 'Warning'); exit 1
}
if ((Ask "要卸载${app}吗？`n`n会删除程序、模型和转写历史。已经转好的文字稿和字幕在视频旁边，不会删除。" 'YesNo' 'Question') -ne 'Yes') { exit }

Set-Location $env:TEMP
$busy = @(Get-Process | Where-Object { $_.Path -and $_.Path.StartsWith("$root\", 'OrdinalIgnoreCase') })
if ($busy.Count) { [void](Ask "${app}还在运行，请先关闭它再卸载。" 'OK' 'Warning'); exit 1 }

# only our own folders by name: never the whole folder, somebody may keep other things in it
$failed = @()
foreach ($n in 'app', '.venv', 'python', 'models', 'work', 'data', 'install.log', 'setup') {
  $p = Join-Path $root $n
  if (Test-Path -LiteralPath $p) { try { Remove-Item -LiteralPath $p -Recurse -Force } catch { $failed += $p } }
}
if ((Test-Path -LiteralPath $root) -and -not (Get-ChildItem -LiteralPath $root -Force)) { Remove-Item -LiteralPath $root }

$shell = New-Object -ComObject WScript.Shell
foreach ($d in 'Desktop', 'Programs') {
  $lnk = Join-Path ([Environment]::GetFolderPath($d)) "$title.lnk"
  if ((Test-Path -LiteralPath $lnk) -and $shell.CreateShortcut($lnk).TargetPath.StartsWith("$root\", 'OrdinalIgnoreCase')) { Remove-Item -LiteralPath $lnk }
}
$exe = Join-Path $env:LOCALAPPDATA 'Microsoft\WindowsApps\transcribe.exe'
if ((Test-Path -LiteralPath $exe) -and [Text.Encoding]::UTF8.GetString([IO.File]::ReadAllBytes($exe)).Contains("$root\.venv")) { Remove-Item -LiteralPath $exe }
foreach ($k in 'HKCU:\Software\Classes\AppUserModelId\LectureTranscriber', 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\LectureTranscriber') {
  if (Test-Path $k) { Remove-Item $k -Recurse }
}
if ($failed.Count) { [void](Ask "大部分已经卸载，这些没有删掉，重启电脑后可以手动删除：`n$($failed -join "`n")" 'OK' 'Warning') }
else { [void](Ask '已经卸载。' 'OK' 'Information') }
