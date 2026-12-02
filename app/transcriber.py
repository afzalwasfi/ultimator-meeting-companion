"""Local speech-to-text with faster-whisper (runs entirely on this PC)."""
from __future__ import annotations

import queue
import threading
from math import gcd
from typing import Callable

import numpy as np

from .audio import Segment

# Whisper's well-known hallucinations on silence / noise
_HALLUCINATIONS = {
    "thank you.", "thanks for watching!", "thank you for watching.", "thanks for watching.",
    "you", "bye.", "so", "okay.", ".", "thank you very much.", "subscribe",
    "please subscribe.", "[music]", "(music)", "[blank_audio]", "[silence]",
}


def to_16k(audio: np.ndarray, rate: int) -> np.ndarray:
    if rate == 16000:
        return audio.astype(np.float32)
    from scipy.signal import resample_poly
    g = gcd(rate, 16000)
    return resample_poly(audio, 16000 // g, rate // g).astype(np.float32)


class Transcriber:
    def __init__(self, on_text: Callable[[Segment, str], None], on_status: Callable[[str], None],
                 on_partial: Callable[[str, str, float, str], None] | None = None):
        self.on_text = on_text
        self.on_status = on_status
        self.on_partial = on_partial
        # "them" segments jump the queue: their questions matter most for latency
        self.q: queue.PriorityQueue = queue.PriorityQueue()   # accurate transcripts (saved)
        self.fq: queue.PriorityQueue = queue.PriorityQueue()  # quick question checks
        self.fthread: threading.Thread | None = None
        self._seq = 0
        self.model = None
        self.fast_model = None
        self.model_key = None
        self.thread: threading.Thread | None = None
        self.language = "en"
        self.prompt = None
        self.echo_guard = True

    _load_lock = threading.Lock()

    def load(self, model_name: str, device: str, compute_type: str, quiet: bool = False) -> None:
        # One load at a time: the background preload at launch and "Start listening"
        # can overlap, and the second caller should just wait for the first.
        with self._load_lock:
            self._load(model_name, device, compute_type, quiet)

    def _load(self, model_name: str, device: str, compute_type: str, quiet: bool) -> None:
        key = (model_name, device, compute_type)
        if self.model is not None and self.model_key == key:
            return
        from faster_whisper import WhisperModel as _WM

        from .config import bundled_model

        def WhisperModel(name, **kw):  # prefer the copy packaged with the app (works offline)
            return _WM(bundled_model("whisper", name) or name, **kw)
        # Early (partial) transcripts only need to spot a finished question quickly:
        # the tiny model is ~2x faster on this kind of CPU with near-identical results on short questions.
        fast_name = "tiny.en" if model_name.endswith(".en") else "tiny"
        try:
            self.fast_model = (None if model_name.startswith("tiny")
                               else WhisperModel(fast_name, device="cpu", compute_type="int8"))
        except Exception:
            self.fast_model = None
        if not quiet:
            self.on_status(f"Loading speech model '{model_name}'"
                           f"{'' if bundled_model('whisper', model_name) else ' (first time downloads it)'}...")
        try:
            self.model = WhisperModel(model_name, device=device, compute_type=compute_type)
        except Exception:
            if device != "cpu":
                self.model = WhisperModel(model_name, device="cpu", compute_type="int8")
            else:
                raise
        self.model_key = key
        # Warm-up through the exact same path as real audio (48 kHz resampling + VAD model),
        # otherwise the first question of a meeting pays several seconds of one-time loading.
        try:
            rng = np.random.default_rng(0)
            noise = (rng.standard_normal(48000 * 2) * 0.05).astype(np.float32)
            self._transcribe(Segment("them", noise, 48000, 0.0, 0.0))
            if self.fast_model is not None:
                self._transcribe(Segment("them", noise, 48000, 0.0, 0.0), vad=False, model=self.fast_model)
        except Exception:
            pass

    def start(self, language: str | None, vocabulary: str, echo_guard: bool) -> None:
        self.language = language or None
        self.prompt = vocabulary.strip() or None
        self.echo_guard = echo_guard
        if self.thread is None or not self.thread.is_alive():
            self.thread = threading.Thread(target=self._run, daemon=True)
            self.thread.start()
        # Quick question checks get their own worker, so they never wait behind the
        # slower, accurate transcription of a previous long sentence.
        if self.fthread is None or not self.fthread.is_alive():
            self.fthread = threading.Thread(target=self._run_fast, daemon=True)
            self.fthread.start()

    def submit(self, seg: Segment) -> None:
        self._seq += 1
        self.q.put((0 if seg.source == "them" else 2, self._seq, seg))

    def submit_partial(self, seg: Segment, priority: int = 1, kind: str = "pause") -> None:
        """Quick transcript with the fast model (for early question detection)."""
        self._seq += 1
        self.fq.put((priority, self._seq, (kind, seg)))

    def backlog(self) -> int:
        return self.q.qsize() + self.fq.qsize()

    def clear(self) -> None:
        """Drop anything still queued (used when a new meeting starts)."""
        for q in (self.q, self.fq):
            try:
                while True:
                    q.get_nowait()
            except queue.Empty:
                pass

    def _run_fast(self) -> None:
        while True:
            _prio, _n, (kind, seg) = self.fq.get()
            if self.model is None:
                continue
            try:
                text = self._transcribe(seg, vad=False, model=self.fast_model)
            except Exception:
                text = ""
            if self.on_partial:
                self.on_partial(seg.source, text, seg.t_start, kind, len(seg.audio))

    def _run(self) -> None:
        while True:
            _prio, _n, seg = self.q.get()
            if self.model is None:
                continue
            # Speaker echo: mic picked up the other side through laptop speakers
            if seg.source == "me" and self.echo_guard and seg.overlap_them > 0.6:
                continue
            try:
                text = self._transcribe(seg)
            except Exception as e:  # keep going on bad chunks
                self.on_status(f"Transcription error: {e}")
                continue
            if text:
                self.on_text(seg, text)

    def _transcribe(self, seg: Segment, vad: bool = True, model=None) -> str:
        model = model or self.model
        audio = to_16k(seg.audio, seg.rate)
        peak = float(np.max(np.abs(audio))) if audio.size else 0.0
        if peak < 1e-3:
            return ""
        if peak < 0.5:  # normalize quiet audio (helps loopback at low volume)
            audio = audio * (0.5 / peak)
        segments, _info = model.transcribe(
            audio,
            language=self.language,
            beam_size=1,
            vad_filter=vad,
            vad_parameters={"min_silence_duration_ms": 400},
            condition_on_previous_text=False,
            initial_prompt=self.prompt,
            without_timestamps=True,
        )
        parts = [s.text.strip() for s in segments if s.no_speech_prob < 0.6 and s.avg_logprob > -1.2]
        text = " ".join(p for p in parts if p).strip()
        if text.lower() in _HALLUCINATIONS:
            return ""
        return text
