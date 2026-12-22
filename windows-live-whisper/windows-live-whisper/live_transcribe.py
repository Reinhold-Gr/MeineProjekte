"""Live-Transkription für Windows mit WASAPI und lokalem Faster-Whisper."""

import argparse
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from queue import SimpleQueue


WHISPER_SAMPLE_RATE = 16_000
MAX_QUEUED_CHUNKS = 12
FLOAT_BYTES = 4


def audio_devices(audio, wasapi):
    for index in range(audio.get_device_count()):
        device = audio.get_device_info_by_index(index)
        if device["hostApi"] == wasapi["index"] and device["maxInputChannels"] > 0:
            yield device


def select_device(audio, wasapi, source, index):
    if index is None:
        if source == "system":
            return audio.get_default_wasapi_loopback()
        index = wasapi["defaultInputDevice"]

    for device in audio_devices(audio, wasapi):
        if device["index"] == index:
            return device
    raise ValueError("Kein passendes WASAPI-Eingabegerät. Geräte mit --list-devices anzeigen.")


def to_whisper_audio(data, sample_rate, channels):
    import av
    import numpy as np

    samples = np.frombuffer(data, dtype=np.float32)
    if channels > 1:
        samples = samples.reshape(-1, channels).mean(axis=1)
    if sample_rate == WHISPER_SAMPLE_RATE:
        return samples

    frame = av.AudioFrame.from_ndarray(samples[None, :], format="flt", layout="mono")
    frame.sample_rate = sample_rate
    resampler = av.AudioResampler(format="flt", layout="mono", rate=WHISPER_SAMPLE_RATE)
    frames = resampler.resample(frame) + resampler.resample(None)
    if not frames:
        return np.empty(0, dtype=np.float32)
    return np.concatenate([frame.to_ndarray().ravel() for frame in frames])


def transcribe_chunks(chunks, model, language, sample_rate, channels, transcript):
    while (chunk := chunks.get()) is not None:
        started, data = chunk
        samples = to_whisper_audio(data, sample_rate, channels)
        if not samples.size:
            continue
        segments, _ = model.transcribe(samples, language=language, beam_size=1, vad_filter=True)
        for segment in segments:
            text = segment.text.strip()
            if text:
                timestamp = started + timedelta(seconds=segment.start)
                line = f"[{timestamp:%H:%M:%S}] {text}"
                transcript.write(line + "\n")
                print(line, flush=True)


def record(audio, pyaudio, device, model, language, chunk_seconds, output):
    sample_rate = int(device["defaultSampleRate"])
    channels = device["maxInputChannels"]
    chunk_bytes = sample_rate * channels * FLOAT_BYTES * chunk_seconds
    chunks = SimpleQueue()
    buffer = bytearray()
    started = None
    backlog_full = False
    input_overflow = False

    def capture(data, frame_count, _time_info, status_flags):
        nonlocal started, backlog_full, input_overflow
        input_overflow |= bool(status_flags & pyaudio.paInputOverflow)
        if not data:
            return None, pyaudio.paContinue
        if not buffer:
            started = datetime.now() - timedelta(seconds=frame_count / sample_rate)
        buffer.extend(data)
        if len(buffer) >= chunk_bytes:
            if chunks.qsize() >= MAX_QUEUED_CHUNKS:
                backlog_full = True
                return None, pyaudio.paComplete
            chunks.put((started, bytes(buffer)))
            buffer.clear()
        return None, pyaudio.paContinue

    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8", buffering=1) as transcript:
        with ThreadPoolExecutor(max_workers=1) as executor:
            worker = executor.submit(
                transcribe_chunks, chunks, model, language, sample_rate, channels, transcript
            )
            try:
                with audio.open(
                    format=pyaudio.paFloat32,
                    channels=channels,
                    rate=sample_rate,
                    input=True,
                    input_device_index=device["index"],
                    frames_per_buffer=sample_rate // 10,
                    stream_callback=capture,
                ) as stream:
                    print(f"Aufnahme läuft. Transkript: {output}\nBeenden mit Strg+C.", flush=True)
                    while stream.is_active() and not worker.done():
                        time.sleep(0.2)
                    if not worker.done() and not backlog_full:
                        raise RuntimeError("Der Audiostream wurde unerwartet beendet.")
            except KeyboardInterrupt:
                print("\nAufnahme beendet. Verarbeite restliches Audio …", flush=True)
            finally:
                # Der Audiostream ist geschlossen. Erst jetzt den letzten Teil abgeben.
                if buffer:
                    chunks.put((started, bytes(buffer)))
                chunks.put(None)
            if backlog_full:
                print("Verarbeite bereits aufgenommenes Audio …", flush=True)
            worker.result()

    if input_overflow:
        print("Audiotreiber meldet einen Überlauf. Das Transkript kann Lücken enthalten.", file=sys.stderr)
    if backlog_full:
        raise RuntimeError("Whisper kam mit der Aufnahme nicht nach. Starte erneut mit --model tiny.")


def format_offset(seconds):
    seconds = int(seconds)
    return f"{seconds // 3600:02d}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"


def file_output_path(audio_path):
    output = audio_path.with_name(f"{audio_path.stem}_transkript.txt")
    if output.exists():
        output = audio_path.with_name(f"{audio_path.stem}_transkript_{datetime.now():%Y%m%d_%H%M%S}.txt")
    return output


def decode_file(audio_path):
    """Liest die erste Tonspur einer Audio- oder Videodatei als 16-kHz-Mono-Float.

    Eigene Dekodierung statt faster_whisper.decode_audio, weil dieses PyAV mit einem
    Parameter aufruft (metadata_errors), den neuere PyAV-Versionen nicht mehr kennen.
    """
    import av
    import numpy as np

    with av.open(str(audio_path)) as container:
        if not container.streams.audio:
            raise ValueError("Die Datei enthält keine Tonspur.")
        resampler = av.AudioResampler(format="flt", layout="mono", rate=WHISPER_SAMPLE_RATE)
        parts = []
        for frame in container.decode(container.streams.audio[0]):
            parts.extend(f.to_ndarray().ravel() for f in resampler.resample(frame))
        parts.extend(f.to_ndarray().ravel() for f in resampler.resample(None))
    return np.concatenate(parts) if parts else np.empty(0, dtype=np.float32)


def transcribe_file(model, audio_path, language, output):
    """Transkribiert eine Audio- oder Videodatei. Zeitstempel sind relativ zum Dateianfang."""
    print(f"\nDatei: {audio_path}", flush=True)
    started = time.monotonic()
    samples = decode_file(audio_path)
    if not samples.size:
        raise ValueError("Die Tonspur ist leer.")
    # Bei Dateien zählt Genauigkeit mehr als Tempo, daher beam_size=5 statt 1 wie im Live-Modus.
    segments, info = model.transcribe(samples, language=language, beam_size=5, vad_filter=True)
    detected = f", erkannte Sprache: {info.language}" if language is None else ""
    print(f"Dauer: {format_offset(info.duration)}{detected}. Transkript: {output}", flush=True)

    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8", buffering=1) as transcript:
        try:
            for segment in segments:
                text = segment.text.strip()
                if text:
                    line = f"[{format_offset(segment.start)}] {text}"
                    transcript.write(line + "\n")
                    progress = min(segment.end / info.duration, 1) if info.duration else 0
                    print(f"{progress:4.0%}  {line}", flush=True)
        except KeyboardInterrupt:
            print(f"\nAbgebrochen. Teiltranskript gespeichert: {output}", flush=True)
            raise
    elapsed = time.monotonic() - started
    print(f"Transkript gespeichert: {output} (Rechenzeit {format_offset(elapsed)})", flush=True)


def load_model(name, offline):
    from faster_whisper import WhisperModel

    print(f"Lade Whisper-Modell '{name}' auf der CPU …", flush=True)
    return WhisperModel(name, device="cpu", compute_type="int8", local_files_only=offline)


def main():
    parser = argparse.ArgumentParser(description="Live-Transkription mit lokalem Whisper unter Windows.")
    parser.add_argument("--file", type=Path, nargs="+", metavar="DATEI",
                        help="Audio- oder Videodatei(en) transkribieren statt live aufzunehmen")
    parser.add_argument("--source", choices=("mic", "system"), default="mic",
                        help="Standardmikrofon (mic) oder Standard-Wiedergabegerät (system)")
    parser.add_argument("--device", type=int, metavar="ID",
                        help="WASAPI-Gerät aus --list-devices; hat Vorrang vor --source")
    parser.add_argument("--list-devices", action="store_true", help="WASAPI-Audiogeräte anzeigen")
    parser.add_argument("--model", choices=("tiny", "base", "small", "medium"),
                        help="Whisper-Modell (Standard: base live, small bei --file)")
    parser.add_argument("--language", default="de", metavar="CODE",
                        help="Sprachcode wie de oder en, oder auto (Standard: de)")
    parser.add_argument("--chunk", type=int, default=10, metavar="SEKUNDEN",
                        help="Dauer pro Audioblock, 1 bis 30 Sekunden (Standard: 10)")
    parser.add_argument("--output", type=Path, metavar="DATEI", help="Pfad zu einer neuen Textdatei")
    parser.add_argument("--offline", action="store_true", help="Nur ein bereits geladenes Modell verwenden")
    args = parser.parse_args()
    if not 1 <= args.chunk <= 30:
        parser.error("--chunk muss zwischen 1 und 30 Sekunden liegen.")
    language = None if args.language == "auto" else args.language

    if args.file:
        if args.device is not None or args.list_devices:
            parser.error("--file lässt sich nicht mit --device oder --list-devices kombinieren.")
        if args.output and len(args.file) > 1:
            parser.error("--output geht nur mit einer einzelnen Datei.")
        missing = [str(path) for path in args.file if not path.is_file()]
        if missing:
            parser.error("Datei nicht gefunden: " + ", ".join(missing))
        if args.output and args.output.exists():
            parser.error(f"Die Ausgabedatei existiert bereits: {args.output}")
        try:
            model = load_model(args.model or "small", args.offline)
            failed = 0
            for audio_path in args.file:
                try:
                    transcribe_file(model, audio_path, language, args.output or file_output_path(audio_path))
                except KeyboardInterrupt:
                    raise
                except Exception as exc:
                    failed += 1
                    print(f"Fehler bei {audio_path}: {exc}", file=sys.stderr)
            return 1 if failed else 0
        except ImportError as exc:
            print(f"Python-Abhängigkeit konnte nicht geladen werden: {exc}\nSiehe Einrichtung in README.md.",
                  file=sys.stderr)
            return 1
        except KeyboardInterrupt:
            return 130
        except Exception as exc:
            print(f"Fehler: {exc}", file=sys.stderr)
            return 1

    if sys.platform != "win32":
        parser.error("Die Audioaufnahme benötigt Windows mit WASAPI.")

    try:
        import pyaudiowpatch as pyaudio

        with pyaudio.PyAudio() as audio:
            wasapi = audio.get_host_api_info_by_type(pyaudio.paWASAPI)
            if args.list_devices:
                for device in audio_devices(audio, wasapi):
                    kind = "Systemton" if device["isLoopbackDevice"] else "Eingang"
                    print(f"{device['index']:>3}  {kind:10}  {device['name']}")
                return 0

            device = select_device(audio, wasapi, args.source, args.device)
            # In einer PyInstaller-exe zeigt __file__ in einen temporären Ordner, daher neben die exe schreiben.
            base_dir = (Path(sys.executable).parent if getattr(sys, "frozen", False)
                        else Path(__file__).resolve().parent)
            output = args.output or base_dir / "transcripts" / (
                f"transcript_{datetime.now():%Y%m%d_%H%M%S_%f}.txt"
            )
            if output.exists():
                raise FileExistsError(f"Die Ausgabedatei existiert bereits: {output}")

            model = load_model(args.model or "base", args.offline)
            print(f"Audiogerät: {device['name']}", flush=True)
            record(audio, pyaudio, device, model, language, args.chunk, output)
            print(f"Transkript gespeichert: {output}")
    except ImportError as exc:
        print(f"Python-Abhängigkeit konnte nicht geladen werden: {exc}\nSiehe Einrichtung in README.md.",
              file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        print(f"Fehler: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
