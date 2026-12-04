"""Capture selected WASAPI playback and optional microphone as mono PCM."""
import argparse
import sys
import time
from contextlib import ExitStack

import numpy as np

from .recording import RATE
from .transcription import MediaError

STEP = 0.02
SAMPLES = round(RATE * STEP)


def endpoints(audio, api):
    host = audio.get_host_api_info_by_type(api.paWASAPI)
    playback, microphones = {}, {}
    for index in range(audio.get_device_count()):
        device = audio.get_device_info_by_index(index)
        if device["hostApi"] != host["index"] or not device["maxInputChannels"]:
            continue
        label = device["name"]
        collection = playback if device["isLoopbackDevice"] else microphones
        if label in collection:
            label = f"{label} ({index})"
        collection[label] = device
    return playback, microphones


def devices():
    try:
        import pyaudiowpatch as api

        with api.PyAudio() as audio:
            playback, microphones = endpoints(audio, api)
            host = audio.get_host_api_info_by_type(api.paWASAPI)
            default_output = None
            if host["defaultOutputDevice"] >= 0:
                try:
                    default_output = audio.get_default_wasapi_loopback()["index"]
                except (OSError, LookupError):
                    pass
            return (sorted(playback, key=lambda label: playback[label]["index"] != default_output),
                    sorted(microphones, key=lambda label: microphones[label]["index"] != host["defaultInputDevice"]))
    except (ImportError, OSError, KeyError) as error:
        raise MediaError("Windows no pudo consultar las entradas y salidas de audio.") from error


class Input:
    def __init__(self, audio, api, device, stack):
        self.channels = device["maxInputChannels"]
        rate = round(device["defaultSampleRate"])
        self.frames = round(rate * STEP)
        self.stream = audio.open(
            format=api.paFloat32, channels=self.channels, rate=rate, input=True,
            input_device_index=device["index"], frames_per_buffer=self.frames,
        )
        stack.callback(self.stream.close)

    def next(self):
        if not self.stream.is_active():
            raise OSError("Dispositivo de audio desconectado.")
        available = self.stream.get_read_available()
        if available < self.frames:
            return np.zeros(SAMPLES, dtype=np.float32)
        if available > self.frames * 5:
            self.stream.read(available - self.frames * 2, exception_on_overflow=False)
        raw = self.stream.read(self.frames, exception_on_overflow=False)
        return mono(raw, self.channels)


def mono(raw, channels):
    signal = np.frombuffer(raw, dtype=np.float32).reshape(-1, channels).mean(axis=1)
    return np.interp(np.linspace(0, len(signal), SAMPLES, endpoint=False), np.arange(len(signal)), signal)


def pcm(playback, microphone=None):
    signal = playback if microphone is None else (playback + microphone) * 0.5
    return (np.clip(signal, -1, 1) * 32767).astype("<i2").tobytes()


def main():
    import pyaudiowpatch as api

    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True)
    parser.add_argument("--microphone", default="")
    args = parser.parse_args()
    try:
        with api.PyAudio() as audio, ExitStack() as stack:
            playback, microphones = endpoints(audio, api)
            output = Input(audio, api, playback[args.output], stack)
            microphone = Input(audio, api, microphones[args.microphone], stack) if args.microphone else None
            deadline = time.monotonic() + STEP * 3
            while True:
                time.sleep(max(0, deadline - time.monotonic()))
                mixed = pcm(output.next(), microphone.next() if microphone else None)
                sys.stdout.buffer.write(mixed)
                sys.stdout.buffer.flush()
                deadline = max(deadline + STEP, time.monotonic())
    except (OSError, ValueError, KeyError, TypeError):
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
