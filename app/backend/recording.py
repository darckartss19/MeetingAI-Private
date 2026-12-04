"""Capture local microphone audio with the installed FFmpeg DirectShow input."""
import re
import subprocess
import sys
import tempfile
import threading
import wave
from pathlib import Path

from .transcription import MAX_AUDIO_SECONDS, MediaError

RATE = 16000
LIMIT = MAX_AUDIO_SECONDS * RATE * 2
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def microphones(ffmpeg: Path) -> list[str]:
    try:
        listing = subprocess.run(
            [str(ffmpeg), "-hide_banner", "-list_devices", "true", "-f", "dshow", "-i", "dummy"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            creationflags=CREATE_NO_WINDOW, timeout=15, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise MediaError("No se pudo consultar la lista de micrófonos de Windows.") from error
    names = re.findall(r'(?m)^\[(?:dshow|in#\d+) @ [^\]]+\][ \t]+"(.+)"[ \t]+\(audio\)', listing.stderr.decode("utf-8", errors="replace"))
    return list(dict.fromkeys(names))


class Recording:
    def __init__(self, root: Path, ffmpeg: Path, device: str):
        self.ffmpeg = ffmpeg
        self.device = device
        self._folder = tempfile.TemporaryDirectory(prefix="recording-", dir=root)
        self.path = Path(self._folder.name) / "microfono.wav"
        self._audio = wave.open(str(self.path), "wb")
        self._audio.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        self._process = None
        self._worker = None
        self._stopping = threading.Event()
        self.frames = 0
        self.level = 0
        self.error = None
        self.sealed = False

    @property
    def active(self) -> bool:
        return self._worker is not None and self._worker.is_alive()

    def _input(self) -> list[str]:
        return ["-f", "dshow", "-i", "audio=" + self.device]

    def _command(self) -> list[str]:
        return [
            str(self.ffmpeg), "-hide_banner", "-loglevel", "error", "-nostdin",
            *self._input(), "-vn", "-ac", "1", "-ar", str(RATE), "-f", "s16le", "pipe:1",
        ]

    def start(self) -> None:
        if self.sealed or self.active or self.frames * 2 >= LIMIT:
            raise MediaError("Esta grabación no puede continuar.")
        self._stopping.clear()
        self.error = None
        self.level = 0
        try:
            self._process = subprocess.Popen(
                self._command(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW,
            )
        except OSError as error:
            raise MediaError("No se pudo iniciar la captura local.") from error
        self._worker = threading.Thread(target=self._collect, name="meetingai-audio", daemon=True)
        self._worker.start()

    def _collect(self) -> None:
        process = self._process
        try:
            with process.stdout as stream:
                while self.frames * 2 < LIMIT:
                    chunk = stream.read(min(8192, LIMIT - self.frames * 2))
                    if not chunk:
                        break
                    usable = len(chunk) - len(chunk) % 2
                    if usable:
                        samples = memoryview(chunk)[:usable].cast("h")
                        self.level = max(max(samples), -min(samples)) * 100 // 32768
                        self._audio.writeframesraw(chunk[:usable])
                        self.frames += usable // 2
            if not self._stopping.is_set() and self.frames * 2 < LIMIT:
                self.error = self.interruption_message
        except OSError:
            self.error = "No se pudo escribir la grabación local."
        finally:
            self.level = 0
            if process.poll() is None:
                process.terminate()
            process.wait()

    def pause(self) -> None:
        if self.active:
            self._stopping.set()
            if self._process.poll() is None:
                self._process.terminate()
            self._worker.join(timeout=5)
            if self.active:
                raise MediaError("Windows aún está cerrando el micrófono.")

    def finish(self) -> Path:
        self.pause()
        if not self.frames:
            raise MediaError("Todavía no hay audio para guardar.")
        if not self.sealed:
            self._audio.close()
            self.sealed = True
        return self.path

    def discard(self) -> None:
        self.pause()
        if not self.sealed:
            self._audio.close()
            self.sealed = True
        self._folder.cleanup()

    interruption_message = "El micrófono dejó de enviar audio."


class SystemRecording(Recording):
    interruption_message = "Windows interrumpió la captura. Comprueba la salida y el micrófono seleccionados."

    def __init__(self, root: Path, ffmpeg: Path, device: str, output: str):
        super().__init__(root, ffmpeg, device)
        self.output = output

    def _command(self) -> list[str]:
        return [str(Path(sys.executable).with_name("python.exe")), "-m", "app.backend.windows_audio",
                "--output", self.output, "--microphone", self.device]
