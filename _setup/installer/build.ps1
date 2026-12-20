# Builds dist\LectureTranscriber-Setup.exe. Needs only Windows and an installed copy of the program
# (its Python and the small model files go into the package; the large files are downloaded during setup).
#   powershell -ExecutionPolicy Bypass -File build.ps1 [-Program D:\LectureTranscriber]
param([string]$Program)
$ErrorActionPreference = 'Stop'
$here = $PSScriptRoot
if (-not $Program) { $Program = Split-Path -Parent (Split-Path -Parent $here) }
$source = if (Test-Path -LiteralPath (Join-Path $here '..\..\app\main.py')) { Join-Path $here '..\..\app' } else { Join-Path $Program 'app' }
$python = if (Test-Path -LiteralPath "$Program\python\python.exe") { "$Program\python" }
          else { ((Get-Content -LiteralPath "$Program\.venv\pyvenv.cfg") -match '^home\s*=')[0].Split('=', 2)[1].Trim() }
$venv = "$Program\.venv\Scripts\python.exe"
$build = Join-Path $here 'build'; $pay = Join-Path $build 'payload'; $dist = Join-Path $here 'dist'
if (Test-Path -LiteralPath $build) { Remove-Item -LiteralPath $build -Recurse -Force }
[void](New-Item -ItemType Directory -Force -Path $pay, $dist, "$here\wheels")

function Copy-Tree($from, $to, [string[]]$dirs, [string[]]$files) {
  robocopy $from $to /E /NFL /NDL /NJH /NJS /NP /XD __pycache__ @dirs /XF *.pyc @files | Out-Null
  if ($LASTEXITCODE -ge 8) { throw "copying $from failed" }
}
Copy-Tree $source "$pay\app" @() @('gui.py')
Copy-Tree $python "$pay\python" @("$python\include", "$python\libs", "$python\tcl", "$python\Scripts", "$python\Lib\test", "$python\Lib\idlelib", "$python\Lib\turtledemo", "$python\Lib\tkinter") @('*.pdb')
Copy-Tree "$Program\models" "$pay\models" @() @('*.safetensors', 'README.md', '*.part', '*.json.tmp')
Get-ChildItem -LiteralPath "$pay\models" -Directory | Where-Object Name -notin 'Qwen3-ASR-1.7B', 'Qwen3-ForcedAligner-0.6B' | Remove-Item -Recurse
Copy-Tree "$here\setup" "$pay\setup" @() @()

# two small packages are published without a ready-made wheel
if (@(Get-ChildItem -LiteralPath "$here\wheels" -Filter *.whl).Count -lt 2) {
  & "$python\python.exe" -I -m pip wheel --no-deps --no-cache-dir --disable-pip-version-check -q -w "$here\wheels" --require-hashes -r "$here\wheels.txt"
  if ($LASTEXITCODE) { throw 'building the wheels failed' }
}
Copy-Tree "$here\wheels" "$pay\setup\wheels" @() @()

# nothing personal may leave this computer
$names = @($env:USERNAME, $env:USERPROFILE) | Where-Object { $_.Length -ge 4 }
$latin = [Text.Encoding]::GetEncoding(28591)
$hits = Get-ChildItem -LiteralPath $pay -Recurse -File | Where-Object { $t = $latin.GetString([IO.File]::ReadAllBytes($_.FullName)); $names | Where-Object { $t.IndexOf($_, [StringComparison]::OrdinalIgnoreCase) -ge 0 } }
if ($hits) { throw "the user's name is in: $($hits.FullName -join ', ')" }

Add-Type -AssemblyName System.IO.Compression.FileSystem
[IO.Compression.ZipFile]::CreateFromDirectory($pay, "$build\payload.zip", 'Optimal', $false)
$csc = "$env:windir\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
$out = "$dist\LectureTranscriber-Setup.exe"
& $csc /nologo /target:winexe /platform:x64 /optimize+ /codepage:65001 "/out:$out" "/win32icon:$source\ui\app.ico" "/win32manifest:$here\Setup.manifest" `
  "/resource:$build\payload.zip,payload.zip" /r:System.IO.Compression.dll /r:System.IO.Compression.FileSystem.dll /r:System.Web.Extensions.dll "$here\Setup.cs"
if ($LASTEXITCODE) { throw 'compiling failed' }
$f = Get-Item -LiteralPath $out
"payload: {0} files, {1:N1} MB" -f @(Get-ChildItem -LiteralPath $pay -Recurse -File).Count, ((Get-ChildItem -LiteralPath $pay -Recurse -File | Measure-Object Length -Sum).Sum / 1MB)
"built:   {0}  {1:N1} MB  sha256 {2}" -f $f.FullName, ($f.Length / 1MB), (Get-FileHash -LiteralPath $out).Hash.ToLower()
