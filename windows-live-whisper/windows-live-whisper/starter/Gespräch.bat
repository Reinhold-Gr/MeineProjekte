@echo off
rem Gespräch aufnehmen: Mikrofon (Ich) und Systemton (Andere) gemeinsam als FLAC plus Live-Transkript.
rem Weitere Optionen werden durchgereicht, z. B. --mic-device 15 --system-device 17
chcp 65001 >nul
"%~dp0LiveWhisper.exe" --source both %*
echo.
pause
