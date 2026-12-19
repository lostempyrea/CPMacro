@echo off
setlocal
cd /d "%~dp0"

if not exist "bin\CpMacroChildSessionHost.exe" (
  if exist "C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe" (
    if not exist "bin" mkdir "bin"
    "C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe" /nologo /target:winexe /r:System.Windows.Forms.dll /r:System.Drawing.dll /out:"bin\CpMacroChildSessionHost.exe" "tools\CpMacroChildSessionHost.cs"
    if errorlevel 1 exit /b 1
  )
)

set EXTRA_DATA=
if exist "bin\CpMacroChildSessionHost.exe" (
  set EXTRA_DATA=--add-data "bin\CpMacroChildSessionHost.exe;bin"
)

python -m PyInstaller --noconfirm --clean --onefile --windowed ^
  --name "CPMacro" ^
  --exclude-module pytest --exclude-module _pytest --exclude-module tkinter ^
  --add-data "config\default_profile.json;config" ^
  --add-data "config\templates;config\templates" ^
  --add-data "webui\static;webui\static" ^
  %EXTRA_DATA% ^
  main.py
if errorlevel 1 exit /b 1

echo Build finished. Output is in dist\CPMacro.exe
if /i not "%~1"=="--no-pause" pause
