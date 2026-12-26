$ErrorActionPreference='Stop'
Set-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
$env:PYTHONUTF8='1'
python -B -c "from PySide6.QtWidgets import QApplication; from studio.theme import logo; a=QApplication([]); assert logo().pixmap(128,128).save('tools/studio.ico','ICO')"
if ($LASTEXITCODE) {throw 'Cannot generate desktop icon'}
$compiler=Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
& $compiler /nologo /target:winexe /codepage:65001 /reference:System.Windows.Forms.dll /win32icon:tools\studio.ico '/out:拾幕 Studio.exe' tools\Launcher.cs
if ($LASTEXITCODE) {throw 'Cannot compile launcher'}
