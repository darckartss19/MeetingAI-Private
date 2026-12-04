import tempfile
import sys
import time
import unittest
import wave
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from app.backend.__main__ import DEFAULT_ROOT, find_ffmpeg
from app.backend.meetings import MeetingError, Meetings
from app.backend.recording import RATE, Recording, SystemRecording, microphones
from app.backend.windows_audio import SAMPLES, mono, pcm


class SyntheticRecording(Recording):
    def _input(self):
        return ["-re", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000"]


class RecordingTests(unittest.TestCase):
    def test_mix_keeps_microphone_and_playback_without_clipping(self):
        timebase = np.arange(SAMPLES) / RATE
        playback = np.sin(2 * np.pi * 500 * timebase)
        mic = np.sin(2 * np.pi * 1000 * timebase)
        samples = np.frombuffer(pcm(playback, mic), dtype="<i2")
        peaks = np.abs(np.fft.rfft(samples))
        self.assertGreater(peaks[10], 2_000_000)
        self.assertGreater(peaks[20], 2_000_000)
        self.assertLessEqual(np.max(np.abs(samples.astype(int))), 32767)
        stereo = np.column_stack([np.full(960, 0.25), np.full(960, 0.75)]).astype("float32")
        np.testing.assert_allclose(mono(stereo.tobytes(), 2), np.full(SAMPLES, .5))
        self.assertGreater(np.max(np.frombuffer(pcm(playback), dtype="<i2")), 32000)

    def test_system_capture_pipe_saves_mixed_audio(self):
        code = (
            "import sys,time,numpy as np; from app.backend.windows_audio import pcm,SAMPLES; "
            "x=np.arange(SAMPLES); "
            "audio=pcm(np.sin(x*np.pi/16),np.sin(x*np.pi/8)); "
            "[(sys.stdout.buffer.write(audio),sys.stdout.buffer.flush(),time.sleep(.02)) for i in range(100)]"
        )
        with tempfile.TemporaryDirectory() as directory, ExitStack() as cleanup:
            store = Meetings(Path(directory) / "private")
            recording = SystemRecording(store.root, Path("ffmpeg"), "test mic", "test output")
            cleanup.callback(recording.discard)
            with patch.object(recording, "_command", return_value=[sys.executable, "-c", code]):
                recording.start()
                deadline = time.monotonic() + 6
                while recording.active and recording.frames < RATE // 4 and time.monotonic() < deadline:
                    time.sleep(.025)
                self.assertGreaterEqual(recording.frames, RATE // 4, recording.error)
                signal = recording.finish()
            with wave.open(str(signal), "rb") as audio:
                self.assertEqual(audio.getframerate(), RATE)
                self.assertGreater(np.max(np.frombuffer(audio.readframes(audio.getnframes()), dtype="<i2")), 0)
            meeting = store.import_media(signal, "Grabación de prueba")
            self.assertTrue((store.media / store.get(meeting)["media_name"]).is_file())

    def test_enumerates_audio_in_both_ffmpeg_log_formats(self):
        log = (
            b'[dshow @ 123] "Microphone" (audio)\n'
            b'[in#0 @ 123] "USB headset" (audio)\n'
            b'[in#0 @ 123] "Camera" (video)\n'
        )
        with patch("app.backend.recording.subprocess.run", return_value=SimpleNamespace(stderr=log)):
            self.assertEqual(microphones(Path("ffmpeg")), ["Microphone", "USB headset"])

    def test_pause_closes_input_and_resume_saves_valid_wav(self):
        try:
            ffmpeg = find_ffmpeg(DEFAULT_ROOT)
        except MeetingError:
            self.skipTest("El FFmpeg local de MeetingAI no está en esta instalación.")
        with tempfile.TemporaryDirectory() as directory, ExitStack() as cleanup:
            store = Meetings(Path(directory) / "private")
            recording = SyntheticRecording(store.root, ffmpeg, "fixture")
            cleanup.callback(recording.discard)
            for device in ("fixture", "replacement"):
                recording.device = device
                expected = recording.frames + 1500
                recording.start()
                deadline = time.monotonic() + 6
                while recording.active and recording.frames < expected and time.monotonic() < deadline:
                    time.sleep(0.025)
                self.assertGreaterEqual(recording.frames, expected, recording.error)
                self.assertGreater(recording.level, 0)
                recording.pause()
                self.assertFalse(recording.active)
                self.assertEqual(recording.level, 0)
                self.assertIsNone(recording.error)
            audio = recording.finish()
            with wave.open(str(audio), "rb") as reader:
                self.assertEqual((reader.getnchannels(), reader.getsampwidth(), reader.getframerate()), (1, 2, RATE))
                self.assertEqual(reader.getnframes(), recording.frames)
            meeting = store.import_media(audio, "Captura sintética")
            recording.discard()
            self.assertTrue((store.media / store.get(meeting)["media_name"]).is_file())
            self.assertFalse(audio.exists())

    def test_interrupted_input_can_be_discarded_without_importing(self):
        ffmpeg = find_ffmpeg(DEFAULT_ROOT)
        with tempfile.TemporaryDirectory() as directory, ExitStack() as cleanup:
            store = Meetings(Path(directory) / "private")
            recording = SyntheticRecording(store.root, ffmpeg, "fixture")
            cleanup.callback(recording.discard)
            recording.start()
            deadline = time.monotonic() + 6
            while recording.active and recording.frames < 1500 and time.monotonic() < deadline:
                time.sleep(0.025)
            self.assertGreaterEqual(recording.frames, 1500)
            recording._process.terminate()
            recording._worker.join(timeout=5)
            self.assertFalse(recording.active)
            self.assertIn("dejó de enviar audio", recording.error)
            self.assertTrue(recording.finish().is_file())
            recording.discard()
            self.assertFalse(recording.path.parent.exists())
            self.assertEqual(store.list(), [])
