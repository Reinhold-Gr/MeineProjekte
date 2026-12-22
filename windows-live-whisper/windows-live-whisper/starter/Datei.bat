@echo off
rem Audio- oder Videodateien transkribieren: Dateien per Drag & Drop auf diese .bat ziehen.
rem Das Transkript landet als <Name>_transkript.txt neben der Audiodatei.
chcp 65001 >nul
if "%~1"=="" (
  echo Bitte eine oder mehrere Audiodateien auf Datei.bat ziehen.
  echo.
  pause
  exit /b 1
)
"%~dp0LiveWhisper.exe" --file %*
echo.
pause
