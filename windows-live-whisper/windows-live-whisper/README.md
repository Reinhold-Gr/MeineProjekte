# Live-Transkription unter Windows

Das Skript transkribiert ein Mikrofon oder den Ton eines Windows-Wiedergabegeräts mit Faster-Whisper auf der CPU. Es zeigt den Text abschnittsweise im Terminal an und schreibt ihn sofort mit Uhrzeit in eine UTF-8-Textdatei. Die Audiodaten bleiben im Arbeitsspeicher. Die Transkription läuft lokal, ohne API-Schlüssel, LLM-Dienst oder separate FFmpeg-Installation.

## Einrichtung

Den gesamten Ordner auf den Windows-Rechner kopieren oder dort entpacken. Das Paket ist für Windows 10 oder 11 mit x64-Prozessor und **Python 3.12 (64 Bit)** ausgelegt. [Python-Download](https://www.python.org/downloads/windows/)

Im entpackten Ordner eine PowerShell öffnen und einmal ausführen.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Falls der Python-Launcher `py` fehlt, funktioniert der erste Befehl auch als `python -m venv .venv`, wenn `python --version` Python 3.12 anzeigt. Die virtuelle Umgebung wird direkt über ihre `python.exe` benutzt.

## Aufnahme starten

**Standardmikrofon** für Diktate oder Gespräche im Raum.

```powershell
.\.venv\Scripts\python.exe .\live_transcribe.py
```

**Systemton** für die Wiedergabe über Standardlautsprecher oder Headset, etwa die anderen Teilnehmer in Teams.

```powershell
.\.venv\Scripts\python.exe .\live_transcribe.py --source system
```

Im Systemtonmodus erfasst WASAPI-Loopback den Ton, den Windows auf dem gewählten Gerät ausgibt. Die eigene Stimme aus dem Mikrofon ist nur enthalten, wenn sie ebenfalls über dieses Gerät wiedergegeben wird. Bei Teams muss das gewählte Gerät mit dem Lautsprecher in den Teams-Einstellungen übereinstimmen.

**Anderes Gerät** anhand seiner Nummer auswählen. Ein `Systemton`-Eintrag steht für eine Wiedergabequelle, ein `Eingang`-Eintrag für ein Mikrofon oder einen anderen Aufnahme-Eingang.

```powershell
.\.venv\Scripts\python.exe .\live_transcribe.py --list-devices
.\.venv\Scripts\python.exe .\live_transcribe.py --device 14
```

`14` durch die Nummer des gewünschten Geräts ersetzen. Sobald `Aufnahme läuft` erscheint, sprechen oder den Systemton abspielen. Die ersten Zeilen kommen nach etwa zehn Sekunden Audio plus Rechenzeit. Mit **Strg+C** die Aufnahme beenden und warten, bis `Transkript gespeichert` erscheint. Das Skript verarbeitet dabei auch den letzten angefangenen Audioblock. Die Datei liegt standardmäßig im Unterordner `transcripts`.

## Modell und Optionen

Beim ersten Start mit einem Modell lädt Faster-Whisper es von Hugging Face herunter. Der Download für das Standardmodell `base` ist rund 150 MB groß. Mit `--offline` lässt sich ein bereits heruntergeladenes Modell ohne Internetzugriff verwenden.

```powershell
.\.venv\Scripts\python.exe .\live_transcribe.py --source system --offline --output .\meeting.txt
```

| Option | Wirkung |
| --- | --- |
| `--model tiny` | Kleineres Modell für langsamere Rechner. `--model small` braucht mehr Rechenzeit und kann genauer sein. |
| `--language en` | Englisch. Standard ist Deutsch (`de`). Mit `--language auto` erkennt Whisper die Sprache pro Audioblock. |
| `--chunk 5` | Fünf Sekunden Audio pro Block. Erlaubt sind 1 bis 30 Sekunden. Kürzere Blöcke liefern früher Text und teilen Sätze häufiger. |
| `--output .\meeting.txt` | Pfad zur Textdatei. Bestehende Dateien bleiben erhalten. |
| `--help` | Alle Optionen anzeigen. |

## Als exe ohne Python

Mit PyInstaller entsteht ein Ordner, der auf Windows-Rechnern ohne Python-Installation läuft.

```powershell
.\.venv\Scripts\python.exe -m pip install pyinstaller
.\.venv\Scripts\pyinstaller.exe --noconfirm --onedir --name LiveWhisper `
  --collect-all ctranslate2 --collect-all faster_whisper --collect-binaries av --collect-binaries pyaudiowpatch `
  live_transcribe.py
Copy-Item .\starter\*.bat .\dist\LiveWhisper\
```

Den Ordner `dist\LiveWhisper` (rund 270 MB) komplett weitergeben. Per Doppelklick startet `Mikrofon.bat` die Aufnahme vom Standardmikrofon, `Systemton.bat` die Aufnahme des Systemtons. Weitere Optionen lassen sich anhängen, etwa `Systemton.bat --model small`. Die Transkripte landen im Unterordner `transcripts` neben der exe. Das Whisper-Modell ist nicht enthalten und wird beim ersten Start heruntergeladen.

## Wenn kein Text erscheint

- **Mikrofon** unter Windows in den Mikrofon-Datenschutzeinstellungen den Zugriff für Desktop-Apps erlauben und in den Soundeinstellungen den Eingangspegel prüfen.
- **Systemton** während der Aufnahme hörbare Sprache abspielen. Falls die App auf einem anderen Headset oder Lautsprecher ausgibt, dessen `Systemton`-Eintrag mit `--device` wählen.
- **Modell fehlt im Offline-Modus** einmal mit Internetzugang und demselben `--model` ohne `--offline` starten.
- **DLL-Fehler beim Laden von CTranslate2** gegebenenfalls die Microsoft Visual C++ Redistributable für x64 installieren. [Microsoft-Download](https://learn.microsoft.com/de-de/cpp/windows/latest-supported-vc-redist)
