@echo off
rem Live-Transkription vom Standardmikrofon. Weitere Optionen werden durchgereicht, z. B. --model small
chcp 65001 >nul
"%~dp0LiveWhisper.exe" %*
echo.
pause
