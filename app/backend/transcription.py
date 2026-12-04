import json
import os
import shutil
import subprocess
import tempfile
import time
import wave
from collections.abc import Callable
from pathlib import Path

MAX_AUDIO_SECONDS = 2 * 60 * 60
MEDIA_OPTIONS = (
    "-nostdin", "-loglevel", "error", "-xerror", "-protocol_whitelist", "file,pipe",
    "-format_whitelist", "wav,mp3,mov",
)


class MediaError(ValueError):
    pass


class Cancelled(MediaError):
    pass


def validate_media(ffmpeg: Path, source: Path) -> None:
    probe = ffmpeg.with_name("ffprobe.exe")
    try:
        result = subprocess.run(
            [str(probe), "-v", "error", "-protocol_whitelist", "file,pipe", "-format_whitelist", "wav,mp3,mov",
             "-select_streams", "a", "-show_entries", "stream=index", "-of", "json", str(source)],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=30, check=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise MediaError("Windows no pudo revisar el audio en el archivo seleccionado.") from error
    if result.returncode:
        raise MediaError("El archivo está dañado o su formato no es compatible.")
    try:
        streams = json.loads(result.stdout).get("streams", [])
    except (ValueError, AttributeError) as error:
        raise MediaError("No se pudo identificar una pista de audio válida.") from error
    if not streams:
        raise MediaError("El video no contiene una pista de audio.")

def decode_audio(ffmpeg: Path, media: Path, wave_path: Path, check_cancelled: Callable[[], None]) -> None:
    if shutil.disk_usage(wave_path.parent).free < 256 * 1024 * 1024:
        raise MediaError("Espacio insuficiente para preparar el audio.")
    command = [
        str(ffmpeg), *MEDIA_OPTIONS,
        "-i", str(media), "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "16000",
        "-t", str(MAX_AUDIO_SECONDS + 1), "-f", "wav", str(wave_path),
    ]
    with subprocess.Popen(
        command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ) as process:
        started = time.monotonic()
        try:
            while True:
                check_cancelled()
                try:
                    process.wait(timeout=0.5)
                    break
                except subprocess.TimeoutExpired:
                    if time.monotonic() - started >= 600:
                        raise MediaError("El tiempo de preparación del audio se agotó.")
        finally:
            if process.poll() is None:
                process.kill()
    if process.returncode:
        raise MediaError("El medio es ilegible o no contiene una pista de audio compatible.")
    with wave.open(os.fspath(wave_path), "rb") as audio:
        frames = audio.getnframes()
        if not frames or frames > MAX_AUDIO_SECONDS * audio.getframerate():
            raise MediaError("El audio está vacío o supera el límite de dos horas.")


def transcribe_audio(
    wave_path: Path, cache: Path, language: str | None, check_cancelled: Callable[[], None] | None = None,
) -> tuple[str, list[dict]]:
    import numpy as np
    from faster_whisper import WhisperModel

    with wave.open(os.fspath(wave_path), "rb") as audio:
        if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) != (1, 2, 16000):
            raise MediaError("El audio preparado no tiene el formato esperado.")
        samples = np.frombuffer(audio.readframes(audio.getnframes()), dtype="<i2").astype(np.float32)
    samples /= 32768.0

    model = WhisperModel(
        "small", device="cpu", compute_type="int8", cpu_threads=6,
        local_files_only=True, download_root=str(cache),
    )
    segments, info = model.transcribe(samples, language=language, vad_filter=True)
    result = []
    for index, segment in enumerate(segments, start=1):
        if check_cancelled:
            check_cancelled()
        if segment.text.strip():
            result.append({
                "id": index,
                "start_ms": round(segment.start * 1000),
                "end_ms": round(segment.end * 1000),
                "text": segment.text.strip(),
            })
    return info.language, result


def audio_clip(ffmpeg: Path, media: Path, root: Path, start_ms: int, end_ms: int) -> bytes:
    duration = min(30_000, end_ms - start_ms)
    if start_ms < 0 or duration <= 0:
        raise MediaError("El segmento no tiene un intervalo de audio válido.")
    with tempfile.TemporaryDirectory(prefix="clip-", dir=root) as work:
        output = Path(work) / "segment.wav"
        command = [
            str(ffmpeg), *MEDIA_OPTIONS, "-ss", f"{start_ms / 1000:.3f}",
            "-i", str(media), "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "16000",
            "-t", f"{duration / 1000:.3f}", "-f", "wav", str(output),
        ]
        try:
            result = subprocess.run(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=20, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired as error:
            raise MediaError("Se agotó el tiempo para preparar el fragmento.") from error
        if result.returncode or not output.is_file() or output.stat().st_size > 1_000_000:
            raise MediaError("No se pudo preparar el fragmento de audio.")
        return output.read_bytes()
