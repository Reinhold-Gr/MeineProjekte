@echo off
rem Live-Transkription des Systemtons (z. B. Teams-Teilnehmer). Weitere Optionen werden durchgereicht.
chcp 65001 >nul
"%~dp0LiveWhisper.exe" --source system %*
echo.
pause
