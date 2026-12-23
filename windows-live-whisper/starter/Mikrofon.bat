@echo off
rem Live-Transkription vom Standardmikrofon, Aufnahme zusätzlich als FLAC. Weitere Optionen werden durchgereicht, z. B. --device 15
chcp 65001 >nul
"%~dp0LiveWhisper.exe" --save-audio %*
echo.
pause
