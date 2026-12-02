"""Audio capture without joining the meeting.

- "Them": WASAPI loopback of the default speaker/headset output, i.e. exactly
  what you hear from Zoom/Teams/Meet/etc.
- "Me":   your microphone.

Each source feeds a Segmenter that uses a simple adaptive energy VAD to cut the
stream into utterances, which are handed to the transcriber.
"""
from __future__ import annotations

import collections
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

import numpy as np

try:
    import pyaudiowpatch as pyaudio
except Exception:  # pragma: no cover
    pyaudio = None


@dataclass
class Segment:
    source: str          # "them" | "me"
    audio: np.ndarray    # float32 mono, native rate
    rate: int
    t_start: float       # wall clock
    t_end: float
    overlap_them: float = 0.0  # fraction of time the other side was also talking


class Segmenter:
    """Adaptive-energy VAD that turns a block stream into utterances."""

    PRE_ROLL_S = 0.3
    SILENCE_S = 0.75
    MAX_LEN_S = 14.0
    MIN_VOICED_S = 0.35

    def __init__(self, source: str, rate: int, on_segment: Callable[[Segment], None],
                 silence_s: float | None = None, on_speech_start: Callable[[str], None] | None = None):
        self.source = source
        self.rate = rate
        self.on_segment = on_segment
        self.on_speech_start = on_speech_start
        if silence_s is not None:
            self.SILENCE_S = silence_s
        self.noise = 0.003
        self.speaking = False
        self.buf: list[np.ndarray] = []
        self.pre: collections.deque = collections.deque()
        self.pre_len = 0
        self.voiced_s = 0.0
        self.t_start = 0.0
        self.last_voice = 0.0
        self.level = 0.0
        self.lock = threading.Lock()
        # recent voiced intervals (used by the echo guard)
        self.intervals: collections.deque = collections.deque(maxlen=200)

    def feed(self, block: np.ndarray) -> None:
        now = time.time()
        rms = float(np.sqrt(np.mean(block * block))) if block.size else 0.0
        self.level = rms
        with self.lock:
            threshold = max(self.noise * 3.0, 0.004)
            voiced = rms > threshold
            dur = block.size / self.rate
            if not self.speaking:
                # update noise floor only during non-speech
                self.noise = 0.97 * self.noise + 0.03 * min(rms, 0.05)
                self.pre.append(block)
                self.pre_len += block.size
                while self.pre and self.pre_len - self.pre[0].size > self.PRE_ROLL_S * self.rate:
                    self.pre_len -= self.pre.popleft().size
                if voiced:
                    self.speaking = True
                    self.buf = list(self.pre)
                    self.pre.clear()
                    self.pre_len = 0
                    self.t_start = now - self.PRE_ROLL_S
                    self.voiced_s = dur
                    self.last_voice = now
                    if self.on_speech_start:
                        self.on_speech_start(self.source)
            else:
                self.buf.append(block)
                if voiced:
                    self.voiced_s += dur
                    self.last_voice = now
                total = sum(b.size for b in self.buf) / self.rate
                if total >= self.MAX_LEN_S:
                    self._flush(now)

    def tick(self, force: bool = False) -> None:
        """Called periodically; closes an utterance after trailing silence even
        if the device stops delivering audio (loopback goes quiet on silence)."""
        with self.lock:
            if self.speaking and (force or time.time() - self.last_voice > self.SILENCE_S):
                self._flush(time.time())

    def _flush(self, now: float) -> None:
        audio = np.concatenate(self.buf) if self.buf else np.zeros(0, np.float32)
        voiced_s = self.voiced_s
        t_start = self.t_start
        self.buf = []
        self.speaking = False
        self.voiced_s = 0.0
        if voiced_s >= self.MIN_VOICED_S and audio.size:
            self.intervals.append((t_start, now))
            self.on_segment(Segment(self.source, audio.astype(np.float32), self.rate, t_start, now))

    def peek(self):
        """Snapshot of the utterance in progress: (audio, t_start, voiced_s, last_voice) or None."""
        with self.lock:
            if not self.speaking or not self.buf:
                return None
            audio = np.concatenate(self.buf)
            return audio[-int(self.MAX_LEN_S * self.rate):], self.t_start, self.voiced_s, self.last_voice

    def voiced_overlap(self, t0: float, t1: float) -> float:
        """Fraction of [t0, t1] during which this source was speaking."""
        if t1 <= t0:
            return 0.0
        ov = 0.0
        spans = list(self.intervals)
        if self.speaking:
            spans.append((self.t_start, time.time()))
        for a, b in spans:
            ov += max(0.0, min(b, t1) - max(a, t0))
        return min(1.0, ov / (t1 - t0))


def list_input_devices() -> list[dict]:
    if pyaudio is None:
        return []
    out = []
    with pyaudio.PyAudio() as pa:
        default_api = pa.get_default_host_api_info()["index"]
        for i in range(pa.get_device_count()):
            d = pa.get_device_info_by_index(i)
            if d.get("maxInputChannels", 0) > 0 and d.get("hostApi") == default_api and not d.get("isLoopbackDevice"):
                out.append({"index": i, "name": d["name"]})
    return out


class AudioCapture:
    BLOCK_S = 0.05

    # How long a pause ends an utterance. Short for the other side so their
    # question reaches the AI as soon as they stop talking.
    SILENCE_THEM = 0.45
    SILENCE_ME = 0.75

    def __init__(self, on_segment: Callable[[Segment], None], capture_system=True,
                 capture_mic=True, mic_device_index=None, echo_guard=True,
                 on_speech_start: Callable[[str], None] | None = None):
        if pyaudio is None:
            raise RuntimeError("PyAudioWPatch is not installed")
        self.on_segment_cb = on_segment
        self.on_speech_start = on_speech_start
        self.capture_system = capture_system
        self.capture_mic = capture_mic
        self.mic_device_index = mic_device_index
        self.echo_guard = echo_guard
        self.pa = None
        self.streams = []
        self.segmenters: dict[str, Segmenter] = {}
        self._stop = threading.Event()
        self._ticker = None
        self.info: dict[str, str] = {}

    # ---- public ----
    def start(self) -> None:
        self.pa = pyaudio.PyAudio()
        errors = []
        if self.capture_system:
            try:
                self._open_loopback()
            except Exception as e:
                errors.append(f"system audio: {e}")
        if self.capture_mic:
            try:
                self._open_mic()
            except Exception as e:
                errors.append(f"microphone: {e}")
        if not self.streams:
            self.stop()
            raise RuntimeError("Could not open any audio source. " + "; ".join(errors))
        self.info["errors"] = "; ".join(errors)
        self._stop.clear()
        self._ticker = threading.Thread(target=self._tick_loop, daemon=True)
        self._ticker.start()

    def stop(self) -> None:
        self._stop.set()
        for s in self.streams:
            try:
                s.stop_stream()
                s.close()
            except Exception:
                pass
        self.streams = []
        for seg in self.segmenters.values():
            seg.tick(force=True)
        if self.pa is not None:
            try:
                self.pa.terminate()
            except Exception:
                pass
            self.pa = None

    def peek(self, source: str):
        seg = self.segmenters.get(source)
        if seg is None:
            return None
        p = seg.peek()
        return None if p is None else (p[0], seg.rate, *p[1:])

    def levels(self) -> dict[str, float]:
        return {k: round(v.level, 4) for k, v in self.segmenters.items()}

    # ---- internals ----
    def _emit(self, seg: Segment) -> None:
        if seg.source == "me" and self.echo_guard and "them" in self.segmenters:
            seg.overlap_them = self.segmenters["them"].voiced_overlap(seg.t_start, seg.t_end)
        self.on_segment_cb(seg)

    def _tick_loop(self) -> None:
        while not self._stop.wait(0.1):
            for seg in list(self.segmenters.values()):
                seg.tick()

    def _make_callback(self, segmenter: Segmenter, channels: int):
        def cb(in_data, frame_count, time_info, status):
            arr = np.frombuffer(in_data, dtype=np.int16).astype(np.float32) / 32768.0
            if channels > 1:
                arr = arr.reshape(-1, channels).mean(axis=1)
            segmenter.feed(arr)
            return (None, pyaudio.paContinue)
        return cb

    def _open_loopback(self) -> None:
        pa = self.pa
        wasapi = pa.get_host_api_info_by_type(pyaudio.paWASAPI)
        speakers = pa.get_device_info_by_index(wasapi["defaultOutputDevice"])
        if not speakers.get("isLoopbackDevice"):
            found = None
            for lb in pa.get_loopback_device_info_generator():
                if speakers["name"] in lb["name"]:
                    found = lb
                    break
            if found is None:
                raise RuntimeError("no WASAPI loopback device for default output")
            speakers = found
        rate = int(speakers["defaultSampleRate"])
        ch = int(speakers["maxInputChannels"])
        seg = Segmenter("them", rate, self._emit, self.SILENCE_THEM, self.on_speech_start)
        stream = pa.open(format=pyaudio.paInt16, channels=ch, rate=rate, input=True,
                         input_device_index=speakers["index"],
                         frames_per_buffer=int(rate * self.BLOCK_S),
                         stream_callback=self._make_callback(seg, ch))
        stream.start_stream()
        self.segmenters["them"] = seg
        self.streams.append(stream)
        self.info["them"] = speakers["name"]

    def _open_mic(self) -> None:
        pa = self.pa
        dev = (pa.get_device_info_by_index(self.mic_device_index)
               if self.mic_device_index is not None else pa.get_default_input_device_info())
        attempts = [(1, 16000), (min(int(dev["maxInputChannels"]), 2), int(dev["defaultSampleRate"]))]
        last = None
        for ch, rate in attempts:
            try:
                seg = Segmenter("me", rate, self._emit, self.SILENCE_ME)
                stream = pa.open(format=pyaudio.paInt16, channels=ch, rate=rate, input=True,
                                 input_device_index=dev["index"],
                                 frames_per_buffer=int(rate * self.BLOCK_S),
                                 stream_callback=self._make_callback(seg, ch))
                stream.start_stream()
                self.segmenters["me"] = seg
                self.streams.append(stream)
                self.info["me"] = dev["name"]
                return
            except Exception as e:  # try next format
                last = e
        raise RuntimeError(str(last))
