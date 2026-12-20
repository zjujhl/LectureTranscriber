# Shows the pages of the setup window next to each other for a look at the layout. Installs nothing.
#   powershell -STA -ExecutionPolicy Bypass -File show_pages.ps1 [-Seconds 60]
param([int]$Seconds = 60)
$exe = Join-Path (Split-Path -Parent $PSScriptRoot) 'dist\LectureTranscriber-Setup.exe'
$a = [Reflection.Assembly]::LoadFile($exe)
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
[System.Windows.Forms.Application]::EnableVisualStyles()
$type = $a.GetType('LectureTranscriberSetup.SetupForm')
$forms = @()
foreach ($page in 'work', 'failed', 'done', 'start') {
  $f = [Activator]::CreateInstance($type)
  $f.StartPosition = 'Manual'
  $f.Location = New-Object System.Drawing.Point((20 + 620 * ($forms.Count % 2)), (20 + 460 * [int][Math]::Floor($forms.Count / 2)))
  $f.TopMost = $true
  $f.Show()
  $f.ShowPage($page)
  if ($page -ne 'done' -and $page -ne 'start') { $f.Progress(0.37, "正在下载模型和运行环境", "3.48 / 9.40 GB　3.2 MB/s　约剩 31 分钟") }
  if ($page -eq 'failed') { ($f.Controls | Where-Object { $_.Text -like '正在下载*' }).Text = "网络断开太久了。检查网络后点「重试」，会接着下载。" }
  $f.Text = "check-$page"
  $forms += $f
}
$end = (Get-Date).AddSeconds($Seconds)
while ((Get-Date) -lt $end) { [System.Windows.Forms.Application]::DoEvents(); Start-Sleep -Milliseconds 50 }
$forms | ForEach-Object { $_.ShowPage('start'); $_.Dispose() }
