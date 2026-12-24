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


def record(audio, pyaudio, device, model, language, chunk_seconds, output, audio_output=None):
    sample_rate = int(device["defaultSampleRate"])
    channels = device["maxInputChannels"]
    chunk_bytes = sample_rate * channels * FLOAT_BYTES * chunk_seconds
    chunks = SimpleQueue()
    buffer = bytearray()
    started = None
    backlog_full = False
    skipped_chunks = 0
    input_overflow = False
    # Mit --save-audio: Rohdaten zusätzlich an einen SourceBuffer, der im Hauptthread nach 16 kHz mono
    # umwandelt und schreibt. So hängt die Audiodatei nicht davon ab, ob Whisper hinterherkommt.
    source = SourceBuffer(device) if audio_output else None

    def capture(data, frame_count, _time_info, status_flags):
        nonlocal started, backlog_full, skipped_chunks, input_overflow
        input_overflow |= bool(status_flags & pyaudio.paInputOverflow)
        if not data:
            return None, pyaudio.paContinue
        if source:
            source.raw.put(data)
        if not buffer:
            started = datetime.now() - timedelta(seconds=frame_count / sample_rate)
        buffer.extend(data)
        if len(buffer) >= chunk_bytes:
            if chunks.qsize() >= MAX_QUEUED_CHUNKS:
                if not source:
                    backlog_full = True
                    return None, pyaudio.paComplete
                skipped_chunks += 1  # Audio wird trotzdem gespeichert, nur das Transkript bekommt eine Lücke
            else:
                chunks.put((started, bytes(buffer)))
            buffer.clear()
        return None, pyaudio.paContinue

    saved_samples = 0
    start_clock = None

    def save_pending(final=False):
        """Nach der Uhr schreiben wie im Gesprächsmodus. Loopback-Pausen werden so zu Stille statt zu fehlen."""
        nonlocal saved_samples
        source.pull(final=final)
        if final:
            count = len(source.pending)
        else:
            count = int((time.monotonic() - start_clock - MIX_LATENCY) * WHISPER_SAMPLE_RATE) - saved_samples
        if count > 0:
            writer.write(source.take(count))
            saved_samples += count

    output.parent.mkdir(parents=True, exist_ok=True)
    writer = FlacWriter(audio_output, "mono") if audio_output else None
    try:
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
                        start_clock = time.monotonic()
                        saving = f"\nAudio: {audio_output}" if audio_output else ""
                        print(f"Aufnahme läuft.{saving}\nTranskript: {output}\nBeenden mit Strg+C.", flush=True)
                        last_skipped = 0
                        while stream.is_active() and not worker.done():
                            time.sleep(0.2)
                            if writer:
                                save_pending()
                            if skipped_chunks > last_skipped:
                                last_skipped = skipped_chunks
                                print("Whisper kommt nicht nach, ein Block fehlt im Transkript "
                                      "(die Audiodatei ist vollständig).", file=sys.stderr, flush=True)
                        if worker.done():
                            worker.result()  # Fehler im Transkriptionsthread hier melden
                        if not backlog_full:
                            raise RuntimeError("Der Audiostream wurde unerwartet beendet.")
                except KeyboardInterrupt:
                    print("\nAufnahme beendet. Verarbeite restliches Audio …", flush=True)
                finally:
                    # Der Audiostream ist geschlossen. Erst jetzt den letzten Teil abgeben.
                    if writer:
                        if start_clock is not None:
                            save_pending(final=True)
                        writer.close()  # sofort, nicht erst nach der Transkription des Rests
                    if buffer:
                        chunks.put((started, bytes(buffer)))
                    chunks.put(None)
                if backlog_full:
                    print("Verarbeite bereits aufgenommenes Audio …", flush=True)
                worker.result()
    finally:
        if writer:
            writer.close()

    if input_overflow:
        print("Audiotreiber meldet einen Überlauf. Das Transkript kann Lücken enthalten.", file=sys.stderr)
    if skipped_chunks:
        print(f"{skipped_chunks} Block/Blöcke fehlen im Transkript. Vollständig nachholen mit:\n"
              f"  --file \"{audio_output}\"", file=sys.stderr)
    if backlog_full:
        raise RuntimeError("Whisper kam mit der Aufnahme nicht nach. Starte erneut mit --model tiny "
                           "oder mit --save-audio, dann läuft die Aufnahme weiter.")


# --- Gespräch: Mikrofon und Systemton gleichzeitig -------------------------------------------

MIX_LATENCY = 0.5        # Sekunden, die der Mischer hinter der Uhr bleibt, damit beide Quellen geliefert haben
MAX_SOURCE_LAG = 1.0     # Mehr Rückstand einer Quelle wird verworfen, damit die Spuren synchron bleiben
SPEAKER_RATIO = 2.0      # So viel lauter muss eine Spur sein, damit eine Zeile Ich/Andere zugeordnet wird


class SourceBuffer:
    """Sammelt die Daten eines WASAPI-Streams und wandelt sie in 16-kHz-Mono-Float um."""

    def __init__(self, device):
        import av
        import numpy as np

        self.device = device
        self.rate = int(device["defaultSampleRate"])
        self.channels = device["maxInputChannels"]
        self.raw = SimpleQueue()
        self.pending = np.empty(0, dtype=np.float32)
        self.resampler = av.AudioResampler(format="flt", layout="mono", rate=WHISPER_SAMPLE_RATE)
        self.overflow = False
        self.dropped = 0.0

    def callback(self, pyaudio):
        def capture(data, _frame_count, _time_info, status_flags):
            self.overflow |= bool(status_flags & pyaudio.paInputOverflow)
            if data:
                self.raw.put(data)
            return None, pyaudio.paContinue
        return capture

    def _convert(self, frame):
        return [f.to_ndarray().ravel() for f in self.resampler.resample(frame)]

    def pull(self, final=False):
        """Neu eingetroffene Daten umwandeln. Läuft im Hauptthread, nicht im Audio-Callback."""
        import av
        import numpy as np

        parts = [self.pending]
        while not self.raw.empty():
            samples = np.frombuffer(self.raw.get(), dtype=np.float32)
            if self.channels > 1:
                samples = samples.reshape(-1, self.channels).mean(axis=1)
            if self.rate == WHISPER_SAMPLE_RATE:
                parts.append(samples)
            else:
                frame = av.AudioFrame.from_ndarray(samples[None, :], format="flt", layout="mono")
                frame.sample_rate = self.rate
                parts.extend(self._convert(frame))
        if final and self.rate != WHISPER_SAMPLE_RATE:
            parts.extend(self._convert(None))
        self.pending = np.concatenate(parts).astype(np.float32, copy=False)

    def take(self, count):
        """Genau count Samples liefern. Fehlendes wird mit Stille aufgefüllt.

        WASAPI-Loopback liefert keine Daten, solange nichts abgespielt wird. Diese Lücken
        werden so zu Stille statt die andere Spur aufzuhalten.
        """
        import numpy as np

        lag = len(self.pending) - count
        if lag > MAX_SOURCE_LAG * WHISPER_SAMPLE_RATE:
            self.pending = self.pending[lag:]
            self.dropped += lag / WHISPER_SAMPLE_RATE
        out, self.pending = self.pending[:count], self.pending[count:]
        if len(out) < count:
            out = np.concatenate([out, np.zeros(count - len(out), dtype=np.float32)])
        return out


class FlacWriter:
    """Schreibt 16-kHz-FLAC, mono oder stereo (Gespräch: Mikrofon links, Systemton rechts)."""

    def __init__(self, path, layout="stereo"):
        import av
        from fractions import Fraction

        self.layout = layout
        self.time_base = Fraction(1, WHISPER_SAMPLE_RATE)
        # Ungepuffert und mit kleinem PyAV-Puffer, damit die Daten laufend auf der Platte landen.
        # Sonst gingen bei einem harten Abbruch bis zu 32 KB (bei leisem Audio Minuten) verloren.
        self.file = open(path, "xb", buffering=0)
        self.container = av.open(self.file, "w", format="flac", buffer_size=4096)
        self.stream = self.container.add_stream("flac", rate=WHISPER_SAMPLE_RATE, layout=layout)
        self.samples_written = 0

    def write(self, *channels):
        """Je Kanal ein gleich langes Float-Array: eines für mono, zwei für stereo."""
        import av
        import numpy as np

        count = len(channels[0])
        if not count:
            return
        pcm = (np.stack(channels, axis=1).clip(-1, 1) * 32767).astype(np.int16)
        frame = av.AudioFrame.from_ndarray(pcm.reshape(1, -1), format="s16", layout=self.layout)
        frame.sample_rate = WHISPER_SAMPLE_RATE
        frame.time_base = self.time_base
        frame.pts = self.samples_written
        self.samples_written += count
        for packet in self.stream.encode(frame):
            self.container.mux(packet)

    def close(self):
        if self.file.closed:
            return
        try:
            for packet in self.stream.encode(None):
                self.container.mux(packet)
            self.container.close()
        finally:
            self.file.close()


def speaker_label(mic, system):
    import numpy as np

    mic_rms = float(np.sqrt(np.mean(mic ** 2))) if len(mic) else 0.0
    system_rms = float(np.sqrt(np.mean(system ** 2))) if len(system) else 0.0
    if mic_rms > SPEAKER_RATIO * system_rms:
        return "Ich: "
    if system_rms > SPEAKER_RATIO * mic_rms:
        return "Andere: "
    return ""


def transcribe_conversation(chunks, model, language, transcript):
    import numpy as np

    while (chunk := chunks.get()) is not None:
        started, mic, system = chunk
        mixed = np.clip(mic + system, -1, 1)
        segments, _ = model.transcribe(mixed, language=language, beam_size=1, vad_filter=True)
        for segment in segments:
            text = segment.text.strip()
            if text:
                first = int(segment.start * WHISPER_SAMPLE_RATE)
                last = int(segment.end * WHISPER_SAMPLE_RATE)
                label = speaker_label(mic[first:last], system[first:last])
                timestamp = started + timedelta(seconds=segment.start)
                line = f"[{timestamp:%H:%M:%S}] {label}{text}"
                transcript.write(line + "\n")
                print(line, flush=True)


def record_conversation(audio, pyaudio, mic_device, system_device, model, language, chunk_seconds,
                        output, audio_output):
    """Mikrofon und Systemton als Stereo-FLAC aufnehmen und live transkribieren.

    Mit model=None (--record-only) entsteht nur die Audiodatei, ohne Textdatei und Whisper.
    """
    from contextlib import ExitStack

    import numpy as np

    transcribe = model is not None
    sources = (SourceBuffer(mic_device), SourceBuffer(system_device))
    chunk_samples = WHISPER_SAMPLE_RATE * chunk_seconds
    chunks = SimpleQueue()
    pending_mic, pending_system = [], []
    pending_samples = 0
    mixed_samples = 0
    skipped_chunks = 0
    chunk_started = None
    start_clock = start_time = None

    def mix(count, writer):
        """count Samples aus beiden Quellen nehmen, speichern und blockweise transkribieren lassen."""
        nonlocal pending_samples, mixed_samples, chunk_started
        if count <= 0:
            return
        mic, system = (source.take(count) for source in sources)
        writer.write(mic, system)
        mixed_samples += count
        if not transcribe:
            return
        if not pending_samples:
            chunk_started = start_time + timedelta(seconds=(mixed_samples - count) / WHISPER_SAMPLE_RATE)
        pending_mic.append(mic)
        pending_system.append(system)
        pending_samples += count
        if pending_samples >= chunk_samples:
            flush_chunk()

    def flush_chunk():
        nonlocal pending_samples, skipped_chunks
        if not pending_samples:
            return
        item = (chunk_started, np.concatenate(pending_mic), np.concatenate(pending_system))
        pending_mic.clear()
        pending_system.clear()
        pending_samples = 0
        # Die Audiodatei hat Vorrang. Kommt Whisper nicht nach, fehlt der Block nur im Transkript.
        if chunks.qsize() >= MAX_QUEUED_CHUNKS:
            skipped_chunks += 1
            print("Whisper kommt nicht nach, ein Block fehlt im Transkript (die Audiodatei ist vollständig).",
                  file=sys.stderr, flush=True)
            return
        chunks.put(item)

    audio_output.parent.mkdir(parents=True, exist_ok=True)
    writer = FlacWriter(audio_output, "stereo")
    try:
        with ExitStack() as stack:
            worker = None
            if transcribe:
                output.parent.mkdir(parents=True, exist_ok=True)
                transcript = stack.enter_context(output.open("x", encoding="utf-8", buffering=1))
                executor = stack.enter_context(ThreadPoolExecutor(max_workers=1))
                worker = executor.submit(transcribe_conversation, chunks, model, language, transcript)
            streams = []
            try:
                for source in sources:
                    streams.append(audio.open(
                        format=pyaudio.paFloat32,
                        channels=source.channels,
                        rate=source.rate,
                        input=True,
                        input_device_index=source.device["index"],
                        frames_per_buffer=source.rate // 10,
                        stream_callback=source.callback(pyaudio),
                    ))
                start_clock = time.monotonic()
                start_time = datetime.now()
                text_info = f"\nTranskript: {output}" if transcribe else " (nur Audio, ohne Transkript)"
                print(f"Aufnahme läuft.\nAudio: {audio_output}{text_info}\nBeenden mit Strg+C.", flush=True)
                while True:
                    time.sleep(0.2)
                    if worker and worker.done():
                        worker.result()  # Fehler im Transkriptionsthread hier melden
                    if not all(stream.is_active() for stream in streams):
                        raise RuntimeError("Ein Audiostream wurde unerwartet beendet.")
                    for source in sources:
                        source.pull()
                    target = int((time.monotonic() - start_clock - MIX_LATENCY) * WHISPER_SAMPLE_RATE)
                    mix(target - mixed_samples, writer)
            except KeyboardInterrupt:
                rest = "Verarbeite restliches Audio …" if transcribe else "Schließe Audiodatei ab …"
                print(f"\nAufnahme beendet. {rest}", flush=True)
            finally:
                for stream in streams:
                    stream.close()
                if start_time is not None:
                    for source in sources:
                        source.pull(final=True)
                    mix(max(len(source.pending) for source in sources), writer)
                    if transcribe:
                        flush_chunk()
                # Audiodatei sofort abschließen, nicht erst nach der Transkription des Rests.
                # Beim Schließen des Fensters bleiben nur wenige Sekunden.
                writer.close()
                chunks.put(None)
            if worker:
                worker.result()
    finally:
        writer.close()

    for source in sources:
        name = source.device["name"]
        if source.overflow:
            print(f"Audiotreiber meldet einen Überlauf bei {name}. Es kann Lücken geben.", file=sys.stderr)
        if source.dropped >= 0.5:
            print(f"{name} lief {source.dropped:.1f} s hinterher, dieser Teil wurde verworfen.", file=sys.stderr)
    if skipped_chunks:
        print(f"{skipped_chunks} Block/Blöcke fehlen im Transkript. Vollständig nachholen mit:\n"
              f"  --file \"{audio_output}\"", file=sys.stderr)


def handle_console_close():
    """Schließen des Konsolenfensters wie Strg+C behandeln, damit die Dateien sauber abgeschlossen werden.

    Windows beendet den Prozess etwa fünf Sekunden nach dem Schließen. Solange der Handler
    wartet, kann der Hauptthread aufräumen. Der Rückgabewert muss referenziert bleiben.
    """
    if sys.platform != "win32":
        return None
    import _thread
    import ctypes

    ctrl_close_event = 2

    @ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_uint)
    def handler(event):
        if event != ctrl_close_event:
            return 0  # Strg+C und Strg+Pause wie bisher behandeln
        _thread.interrupt_main()
        time.sleep(4.5)
        return 1

    ctypes.windll.kernel32.SetConsoleCtrlHandler(handler, True)
    return handler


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
    parser.add_argument("--source", choices=("mic", "system", "both"),
                        help="Standardmikrofon (mic), Standard-Wiedergabegerät (system) oder beides als "
                             "Gespräch mit FLAC-Aufnahme (both)")
    parser.add_argument("--device", type=int, metavar="ID",
                        help="WASAPI-Gerät aus --list-devices; hat Vorrang vor --source mic/system")
    parser.add_argument("--mic-device", type=int, metavar="ID",
                        help="Mikrofon für --source both (Standard: Standardmikrofon)")
    parser.add_argument("--system-device", type=int, metavar="ID",
                        help="Systemton-Gerät für --source both (Standard: Standard-Wiedergabegerät)")
    parser.add_argument("--list-devices", action="store_true", help="WASAPI-Audiogeräte anzeigen")
    parser.add_argument("--model", choices=("tiny", "base", "small", "medium"),
                        help="Whisper-Modell (Standard: base live, small bei --file)")
    parser.add_argument("--language", default="de", metavar="CODE",
                        help="Sprachcode wie de oder en, oder auto (Standard: de)")
    parser.add_argument("--chunk", type=int, default=10, metavar="SEKUNDEN",
                        help="Dauer pro Audioblock, 1 bis 30 Sekunden (Standard: 10)")
    parser.add_argument("--output", type=Path, metavar="DATEI", help="Pfad zu einer neuen Textdatei")
    parser.add_argument("--offline", action="store_true", help="Nur ein bereits geladenes Modell verwenden")
    parser.add_argument("--save-audio", action="store_true",
                        help="Aufnahme zusätzlich als FLAC neben dem Transkript speichern "
                             "(bei --source both immer aktiv)")
    parser.add_argument("--record-only", action="store_true",
                        help="Mikrofon und Systemton nur als FLAC aufnehmen, ohne Whisper und ohne "
                             "Transkript (später mit --file transkribieren)")
    args = parser.parse_args()
    if not 1 <= args.chunk <= 30:
        parser.error("--chunk muss zwischen 1 und 30 Sekunden liegen.")
    language = None if args.language == "auto" else args.language
    if args.source is None:
        args.source = "both" if args.record_only else "mic"
    if args.record_only and args.source != "both":
        parser.error("--record-only nimmt immer Mikrofon und Systemton auf (--source both).")

    if args.file:
        if args.device is not None or args.list_devices:
            parser.error("--file lässt sich nicht mit --device oder --list-devices kombinieren.")
        if args.save_audio or args.record_only:
            parser.error("--save-audio und --record-only gelten nur für Live-Aufnahmen, nicht für --file.")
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
    conversation = args.source == "both"
    if conversation and args.device is not None:
        parser.error("Bei --source both die Geräte mit --mic-device und --system-device wählen.")
    if not conversation and (args.mic_device is not None or args.system_device is not None):
        parser.error("--mic-device und --system-device gelten nur für --source both.")
    close_handler = handle_console_close()  # noqa: F841 – Referenz halten, sonst räumt Python den Handler weg

    try:
        import pyaudiowpatch as pyaudio

        with pyaudio.PyAudio() as audio:
            wasapi = audio.get_host_api_info_by_type(pyaudio.paWASAPI)
            if args.list_devices:
                for device in audio_devices(audio, wasapi):
                    kind = "Systemton" if device["isLoopbackDevice"] else "Eingang"
                    print(f"{device['index']:>3}  {kind:10}  {device['name']}")
                return 0

            # In einer PyInstaller-exe zeigt __file__ in einen temporären Ordner, daher neben die exe schreiben.
            base_dir = (Path(sys.executable).parent if getattr(sys, "frozen", False)
                        else Path(__file__).resolve().parent)
            prefix = "aufnahme" if args.record_only else "gespraech" if conversation else "transcript"
            output = args.output or base_dir / "transcripts" / (
                f"{prefix}_{datetime.now():%Y%m%d_%H%M%S_%f}.txt"
            )
            save_audio = conversation or args.save_audio
            audio_output = output.with_suffix(".flac") if save_audio else None
            to_check = [audio_output] if args.record_only else [output, audio_output] if save_audio else [output]
            for path in to_check:
                if path.exists():
                    raise FileExistsError(f"Die Ausgabedatei existiert bereits: {path}")

            if conversation:
                mic_device = select_device(audio, wasapi, "mic", args.mic_device)
                system_device = select_device(audio, wasapi, "system", args.system_device)
                model = None if args.record_only else load_model(args.model or "base", args.offline)
                print(f"Mikrofon (links, Ich): {mic_device['name']}", flush=True)
                print(f"Systemton (rechts, Andere): {system_device['name']}", flush=True)
                record_conversation(audio, pyaudio, mic_device, system_device, model, language,
                                    args.chunk, output, audio_output)
            else:
                device = select_device(audio, wasapi, args.source, args.device)
                model = load_model(args.model or "base", args.offline)
                print(f"Audiogerät: {device['name']}", flush=True)
                record(audio, pyaudio, device, model, language, args.chunk, output, audio_output)
            if audio_output:
                print(f"Audio gespeichert: {audio_output}")
            if args.record_only:
                print("Transkript erstellen: die FLAC-Datei auf Datei.bat ziehen "
                      f"oder --file \"{audio_output}\"")
            else:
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
