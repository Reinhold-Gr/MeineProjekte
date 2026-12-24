@echo off
rem Nur aufnehmen: Mikrofon (links) und Systemton (rechts) als FLAC, ohne Whisper und ohne Transkript.
rem Transkript später: die FLAC-Datei auf Datei.bat ziehen. Weitere Optionen werden durchgereicht.
chcp 65001 >nul
"%~dp0LiveWhisper.exe" --record-only %*
echo.
pause
