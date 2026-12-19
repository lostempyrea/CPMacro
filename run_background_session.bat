@echo off
setlocal
cd /d "%~dp0"
if not exist "bin\CpMacroChildSessionHost.exe" (
  if exist "C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe" (
    if not exist "bin" mkdir "bin"
    "C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe" /nologo /target:winexe /r:System.Windows.Forms.dll /r:System.Drawing.dll /out:"bin\CpMacroChildSessionHost.exe" "tools\CpMacroChildSessionHost.cs"
    if errorlevel 1 (
      echo Failed to compile CpMacroChildSessionHost.exe
      pause
      exit /b 1
    )
  )
)
start "" "bin\CpMacroChildSessionHost.exe" 1920 1080
