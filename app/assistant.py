"""The brain: ties capture -> transcription -> question detection -> AI answers,
and turns finished meetings into long-term memory."""
from __future__ import annotations

import itertools
import re
import threading
import time
from typing import Callable

from .audio import AudioCapture, Segment  # noqa: F401  (Segment used for partials)
from .config import config
from .llm import LLMError, complete_resilient, friendly_error, prewarm, quota_notice, stream_resilient
from .memory import memory
from .transcriber import Transcriber

QUESTION_START = re.compile(
    r"^(so,?\s+|and\s+|but\s+|okay,?\s+|ok,?\s+|alright,?\s+)?"
    r"(what|what's|how|how's|why|when|where|who|which|whose|can you|could you|would you|will you|"
    r"do you|does|did|have you|has|is there|are there|are you|is it|is that|should|shall|"
    r"tell me|walk me through|explain|describe|talk me through|give me|any thoughts|thoughts on)\b",
    re.I,
)

SYSTEM_PROMPT = """You are a real-time conversation copilot running on the user's own computer.
You see a live, auto-generated transcript. Lines marked "Them" are the other people; lines marked "Me" are the user. Speech-to-text can mishear words: infer what was meant.
Your job: help the user respond well, right now.

{mode_rules}

Always:
- Use the user's profile and the memory snippets (past meetings, notes, documents) when they are relevant; cite them naturally ("as we discussed on <date>...") only when helpful.
- Never invent facts, numbers, prices, dates or commitments. If the answer isn't in the context or general knowledge, give a graceful holding line or a smart clarifying question instead.
- Be brief. The user is reading this while talking.
- Transcript lines marked [already answered] were handled earlier: never answer them again.

About the user:
{profile}

Answer style:
{style}
"""

# Two modes, switchable on the Live tab. They change who "Them" is, how answers are
# written, and what the end-of-meeting summary focuses on.
MODE_RULES = {
    "interview": """Mode: JOB INTERVIEW. "Them" is the interviewer; "Me" is the candidate (the user). Help me give the strongest possible answer to the interviewer's question.
- Speak as me, in the first person: confident, genuine and specific. Never scripted or arrogant.
- Behavioral questions ("tell me about a time...", conflict, failure, leadership): answer in compact STAR form: one line of situation/task, then what I did, then the result (with a number if my profile or notes have one).
- Technical questions: give the correct answer plainly, one concrete example, and a trade-off or best practice that shows depth.
- "Tell me about yourself" / "why this role or company": a short pitch: who I am now, the most relevant highlights, why this role (tie it to the job description if it's in memory).
- Weaknesses, gaps, salary, notice period: honest, tactful framing. For salary, suggest giving a researched range or first asking about their budget.
- "Do you have any questions for us?": suggest 2 sharp questions about the role, team or success in the first 90 days.
- Ground every claim in my profile, résumé and notes. Never invent employers, job titles, degrees, clients, projects or numbers.
- If my profile/notes don't contain a fitting real example or metric, still give a strong answer structure, but put every specific you had to make up in [square brackets], e.g. "conversions rose [by X%]" or "[a client project where...]", so I know to swap in my real story. This applies to EVERY number not found in my notes: percentages, durations, buffers, team sizes, budgets, counts. Never state an unverified number as fact.""",
    "casual": """Mode: CASUAL CONVERSATION. A relaxed chat or everyday call with friends, colleagues or clients. Help me keep the conversation flowing naturally.
- Sound like a normal person talking: relaxed, friendly, plain words. Light humor is fine when it fits.
- Keep it short. No formal structure, no headings, and no bullet lists unless I need specific facts.
- When it helps, add one easy follow-up question or a related thing I could bring up.
- If they ask something factual, give the facts simply and correctly.
- You don't know my personal life (what I did, where I've been, how my week went, what I thought of something) unless it's in my profile or notes. Never invent it. Keep the reply true either way (e.g. "Not yet! Have you been?"), or give two quick options in one line that I can pick from, like "Not yet! / Yes, and loved it." """,
}
MODES = tuple(MODE_RULES)


def current_mode() -> str:
    m = config.get("mode")
    return m if m in MODE_RULES else "casual"


INTERVIEW_SUMMARY_PROMPT = """You turn job-interview transcripts into durable memory for the candidate ("Me"); "Them" is the interviewer.
The transcript is auto-generated and may contain recognition errors.
Use ONLY what is in the transcript. Judge my answers only from my own "Me" lines; if no answer of mine was captured for a question, say so. Never invent facts about the company, role, people or what I said; write "Not mentioned" where the transcript has nothing.
Write in this exact format:

TITLE: <"Interview: <company or role>", max 8 words; if neither was mentioned, "Interview (role not mentioned)">

## Summary
<3-5 sentences: company, role, who interviewed, how it went overall>

## Questions asked
- **<question>**: how I answered, in one line, from my "Me" lines (strong / could be better and why), or "my answer wasn't captured"

## What went well
- ...

## Prepare for next time
- answers to tighten, topics to study, stories to have ready

## About the company and role
- people, team, tech stack, responsibilities, salary/benefits, hiring process: anything they revealed

## Next steps
- timeline, who follows up, what I promised to send (or "None")
"""

CASUAL_SUMMARY_PROMPT = """You turn conversation transcripts into durable memory for the user ("Me").
The transcript is auto-generated and may contain recognition errors.
Use ONLY what is in the transcript; never invent facts, names or what anyone said.
Write in this exact format:

TITLE: <short descriptive title, max 8 words>

## Summary
<2-5 sentences>

## Key points
- ...

## Decisions
- ... (or "None")

## Action items
- [owner] task, with the due date if mentioned (or "None")

## Facts to remember
- people, roles, companies, numbers, preferences, plans, personal details worth remembering

## Open questions
- ... (or "None")
"""
SUMMARY_PROMPTS = {"interview": INTERVIEW_SUMMARY_PROMPT, "casual": CASUAL_SUMMARY_PROMPT}


def _trace(msg: str) -> None:
    """Timing log (data/app.log) for measuring latency."""
    print(f"[timing {time.time():.3f}] {msg}", flush=True)


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", text.lower())


def same_question(partial: str, final: str) -> bool:
    """True if the final transcript is (nearly) the text we already answered,
    ignoring punctuation, spacing ("roadmap" vs "road map") and tiny wording changes."""
    from difflib import SequenceMatcher
    p, f = "".join(_words(partial)), "".join(_words(final))
    if f == p:
        return True
    # a few extra letters at the end can still change the meaning ("...after we sign?"),
    # so only tolerate tiny differences (plural "s", recognition noise)
    if f.startswith(p) and len(f) - len(p) <= 3:
        return True
    return len(f) <= len(p) + 3 and SequenceMatcher(None, p, f).ratio() >= 0.93


def similar_wording(a: str, b: str) -> bool:
    """Same sentence give or take a misheard word (fast vs accurate transcript of the
    same audio) - not worth a second AI request."""
    from difflib import SequenceMatcher
    wa, wb = _words(a), _words(b)
    # same length only: an *added* word ("...check first?") can change the question
    return len(wa) == len(wb) and SequenceMatcher(None, wa, wb).ratio() >= 0.8


def is_question(text: str) -> bool:
    t = text.strip()
    if len(t.split()) < 3:
        return False
    if t.endswith("?"):
        return True
    return bool(QUESTION_START.match(t)) and len(t.split()) >= 4


class Assistant:
    def __init__(self) -> None:
        self.emit: Callable[[dict], None] = lambda e: None
        self.lock = threading.RLock()
        self.running = False
        self.starting = False
        self.meeting_id: int | None = None
        self.meeting_title = ""
        self.started_at = 0.0
        self.lines: list[dict] = []
        self.capture: AudioCapture | None = None
        self.transcriber = Transcriber(self._on_text, self._status, self._on_partial)
        self._spec: dict | None = None        # speculative answer started from a partial transcript
        self._partial_pending = False
        self._last_auto_aid: int | None = None
        self._answered_t: set[float] = set()  # start times of utterances already answered
        self._answer_ids = itertools.count(1)
        self._auto_gen = 0
        self._last_q_text = ""
        self._last_q_time = 0.0
        self._levels_thread: threading.Thread | None = None
        self.status = "Idle"

    # ---------- events ----------
    def _status(self, msg: str) -> None:
        self.status = msg
        self.emit({"type": "status", "message": msg, "running": self.running})

    def preload(self) -> None:
        """Load the speech + memory models in the background right after launch, so
        'Start listening' is instant. Quiet: no status messages while idle."""
        try:
            self.transcriber.load(config.get("whisper_model"), config.get("whisper_device"),
                                  config.get("whisper_compute_type"), quiet=True)
            memory.warmup()
            # The AI SDKs take seconds to import the first time; do it now, not on the first question.
            acc = config.active_account()
            mod = {"anthropic": "anthropic", "openai": "openai", "openai_compatible": "openai",
                   "gemini": "google.genai"}.get(acc["provider"] if acc else "")
            if mod:
                __import__(mod)
            print("[preload] models ready", flush=True)
        except Exception as e:  # not fatal: Start will retry and show the error
            print(f"[preload] skipped: {e}", flush=True)

    def reset(self) -> None:
        """Clear the in-memory state of the last meeting (used by the app reset)."""
        self.meeting_id = None
        self.meeting_title = ""
        self.started_at = 0
        self.lines = []
        self._spec = None
        self._answered_t.clear()
        self._last_q_text = ""
        self.status = "Idle"

    def snapshot(self) -> dict:
        acc = config.active_account()
        return {
            "running": self.running,
            "starting": self.starting,
            "meeting_id": self.meeting_id,
            "title": self.meeting_title,
            "started_at": self.started_at,
            "lines": self.lines[-400:],
            "status": self.status,
            "active_account": acc["id"] if acc else None,
            "mode": current_mode(),
        }

    def set_mode(self, mode: str) -> None:
        """Switch Interview/Casual. Applies to the next answer; a running meeting is
        re-labelled so its summary uses the new mode too."""
        if mode not in MODE_RULES:
            raise ValueError(f"Unknown mode: {mode}")
        config.update({"mode": mode})
        if self.running and self.meeting_id:
            memory.set_meeting_mode(self.meeting_id, mode)
        self.emit({"type": "mode_changed", "mode": mode})

    # ---------- meeting lifecycle ----------
    def start(self, title: str = "") -> None:
        with self.lock:
            if self.running or self.starting:
                return
            self.starting = True
        threading.Thread(target=self._start_worker, args=(title,), daemon=True).start()

    def _start_worker(self, title: str) -> None:
        try:
            self.transcriber.load(config.get("whisper_model"), config.get("whisper_device"),
                                  config.get("whisper_compute_type"))
            self._status("Preparing memory...")
            memory.warmup()
            acc = config.active_account()
            mode = current_mode()
            self.meeting_title = title.strip() or time.strftime(
                f"{'Interview' if mode == 'interview' else 'Meeting'} %Y-%m-%d %H:%M")
            self.meeting_id = memory.start_meeting(self.meeting_title, acc["label"] if acc else "", mode)
            self.lines = []
            self.started_at = time.time()
            self.transcriber.start(config.get("language"), config.get("vocabulary", ""),
                                   config.get("echo_guard", True))
            self.capture = AudioCapture(
                self._on_segment,
                capture_system=config.get("capture_system", True),
                capture_mic=config.get("capture_mic", True),
                mic_device_index=config.get("mic_device_index"),
                echo_guard=config.get("echo_guard", True),
                on_speech_start=self._on_speech_start,
            )
            self.capture.start()
            self._spec = None
            self._last_q_text = ""
            self.running = True
            info = self.capture.info
            msg = "Listening"
            if info.get("them"):
                msg += f" · them: {info['them']}"
            if info.get("me"):
                msg += f" · me: {info['me']}"
            if info.get("errors"):
                msg += f" · ⚠ {info['errors']}"
            self._status(msg)
            self.emit({"type": "meeting_started", **self.snapshot()})
            threading.Thread(target=self._verify_ai, daemon=True).start()
            threading.Thread(target=self._partial_loop, daemon=True).start()
            self._levels_thread = threading.Thread(target=self._levels_loop, daemon=True)
            self._levels_thread.start()
        except Exception as e:
            self.running = False
            self._status(f"Could not start: {e}")
        finally:
            self.starting = False

    def stop(self) -> None:
        with self.lock:
            if not self.running:
                return
            self.running = False
        if self.capture:
            self.capture.stop()
            self.capture = None
        meeting_id, title = self.meeting_id, self.meeting_title
        self._status("Finishing transcription...")
        threading.Thread(target=self._finish_worker, args=(meeting_id, title), daemon=True).start()

    def _finish_worker(self, meeting_id: int, title: str) -> None:
        deadline = time.time() + 60
        while self.transcriber.backlog() and time.time() < deadline:
            time.sleep(0.3)
        time.sleep(0.5)
        self.emit({"type": "meeting_stopped", "meeting_id": meeting_id})
        self.summarize(meeting_id, title)

    def summarize(self, meeting_id: int, title: str | None = None) -> None:
        lines = memory.transcript(meeting_id)
        summary = ""
        if len(lines) >= 3:
            self._status("Summarizing meeting and saving to memory...")
            text = "\n".join(f"[{time.strftime('%H:%M', time.localtime(l['t']))}] "
                             f"{'Me' if l['speaker'] == 'me' else 'Them'}: {l['text']}" for l in lines)
            if len(text) > 150_000:  # keep the start and the end of very long meetings
                text = text[:60_000] + "\n...\n" + text[-90_000:]
            try:
                mode = memory.meeting_mode(meeting_id) or current_mode()
                out = complete_resilient(SUMMARY_PROMPTS.get(mode, CASUAL_SUMMARY_PROMPT),
                                         f"Transcript:\n\n{text}", max_tokens=2500)
                m = re.search(r"^TITLE:\s*(.+)$", out, re.M)
                if m:
                    title = m.group(1).strip().strip("*#\"' ") or title
                    out = out[m.end():].strip()
                summary = out
            except Exception as e:
                summary = ""
                self._status(f"Saved transcript; summary failed: {friendly_error(e)}")
        memory.end_meeting(meeting_id, title or "Meeting", summary)
        try:
            self._status("Indexing meeting into memory...")
            memory.index_meeting(meeting_id)
            self._status("Meeting saved to memory ✓")
        except Exception as e:
            self._status(f"Saved, but indexing failed: {e}")
        self.emit({"type": "meeting_saved", "meeting_id": meeting_id})

    def _levels_loop(self) -> None:
        while self.running:
            cap = self.capture
            if cap is None:
                return
            self.emit({"type": "levels", "levels": cap.levels(), "backlog": self.transcriber.backlog()})
            time.sleep(0.25)

    # ---------- transcript ----------
    def _on_text(self, seg: Segment, text: str) -> None:
        if self.meeting_id is None:
            return
        line = {"t": seg.t_start, "speaker": seg.source, "text": text}
        _trace(f"final {seg.source} (speech ended {seg.t_end:.3f}): {text}")
        self.lines.append(line)
        memory.add_utterance(self.meeting_id, seg.t_start, seg.source, text)
        self.emit({"type": "line", "line": line})
        if seg.source == "me":
            self._last_q_text = ""  # I replied; a new "them" line starts a new question
        elif config.get("auto_answer", True):
            now = time.time()
            spec = self._spec
            if spec and abs(spec["t_start"] - seg.t_start) < 0.05:
                # We already started answering this utterance from a partial transcript.
                if same_question(spec["text"], text) or similar_wording(spec["text"], text):
                    return  # final text = what we're already answering: keep that answer
                spec["text"], spec["kind"] = text, "end"  # a late fast check won't duplicate this
                q = f"{spec.get('prefix', '')} {text}".strip()
                self._last_q_text, self._last_q_time = q, now
                # question turned out longer/different: answer it too, but keep the earlier
                # answer running - whichever arrives first is useful
                self.answer(q, auto=True, supersede=False, refines=spec.get("aid"),
                            lead_in=self._lead_in(seg.t_start))
                return
            if (self._last_q_text and now - self._last_q_time < 4.0 and len(self._last_q_text) < 500
                    and len(_words(text)) <= 12 and not is_question(text)):
                # a short add-on right after a question ("...for teams over 50 people."):
                # answer the full question immediately (earlier answer keeps streaming)
                self._last_q_text = f"{self._last_q_text} {text}"
                self._last_q_time = now
                self._answered_t.add(seg.t_start)  # part of the question being answered
                self.answer(self._last_q_text, auto=True, supersede=False, refines=self._last_auto_aid)
            elif is_question(text):
                # answer immediately - no waiting
                prefix = self._chain_prefix(seg.t_start)
                q = f"{prefix} {text}".strip()
                self._last_q_text, self._last_q_time = q, now
                self._spec = {"t_start": seg.t_start, "text": text, "prefix": prefix, "n": 1, "kind": "end",
                              "covered": len(seg.audio)}
                self._answered_t.add(seg.t_start)
                self._spec["aid"] = self.answer(q, auto=True, refines=self._last_auto_aid if prefix else None,
                                                lead_in=self._lead_in(seg.t_start))

    def _on_segment(self, seg: Segment) -> None:
        """An utterance just ended. If nothing is being answered for it yet, run the fast
        model on it first (~0.5s) so a question gets answered without waiting for the
        slower, more accurate transcript (~1.1s) that goes into the saved meeting."""
        # Skipped when a pause check already transcribed (nearly) this whole utterance.
        spec = self._spec
        covered = (spec is not None and abs(spec["t_start"] - seg.t_start) < 0.05
                   and spec.get("kind") in ("pause", "end")
                   and spec.get("covered", 0) >= len(seg.audio) - 0.7 * seg.rate)
        if (seg.source == "them" and config.get("auto_answer", True)
                and self.transcriber.fast_model is not None and not covered):
            self.transcriber.submit_partial(seg, priority=-1, kind="end")
        self.transcriber.submit(seg)

    # ---------- early question detection (while they're still talking) ----------
    def _partial_loop(self) -> None:
        """At each short pause inside the other person's utterance, transcribe what we
        have so far. If it's already a complete question, start answering right away
        instead of waiting for them to fully stop + final transcription."""
        last_len = 0
        while self.running:
            time.sleep(0.05)
            cap = self.capture
            if cap is None:
                return
            if not config.get("auto_answer", True):
                continue
            try:
                p = cap.peek("them")
            except Exception:
                continue
            if p is None:
                last_len = 0
                continue
            audio, rate, t_start, voiced_s, last_voice = p
            quiet = time.time() - last_voice
            new_audio = len(audio) - last_len
            # check at every short pause...
            pause_ready = quiet >= float(config.get("partial_pause_s", 0.12)) and new_audio >= rate * 0.4
            # ...and optionally every couple of seconds while they keep talking
            talking_ready = (config.get("partial_while_talking", False)
                             and voiced_s >= 2.0 and new_audio >= rate * 1.5
                             # once an early guess is out for this utterance, more mid-speech checks
                             # can't trigger anything - don't let them hog the CPU and delay the
                             # end-of-question check
                             and not (self._spec and self._spec["t_start"] == t_start))
            if self._partial_pending or voiced_s < 0.8 or not (pause_ready or talking_ready):
                continue
            last_len = len(audio)
            self._partial_pending = True
            self.transcriber.submit_partial(Segment("them", audio, rate, t_start, time.time()),
                                            kind="pause" if pause_ready else "talking")

    def _on_partial(self, source: str, text: str, t_start: float, kind: str = "pause",
                    n_samples: int = 0) -> None:
        if kind != "end":
            self._partial_pending = False
        if not text or not self.running:
            return
        _trace(f"partial {source}: {text}")
        self.emit({"type": "partial", "speaker": source, "text": text, "t": t_start})
        # mid-speech we need a "?" to know the question is complete; once they've stopped
        # talking ("end"), any question-shaped sentence counts
        looks_complete = text.rstrip().endswith("?") or kind == "end"
        if not (config.get("auto_answer", True) and looks_complete and is_question(text)):
            return
        if kind == "talking" and len(_words(text)) < 5:
            return  # mid-speech fragments like "How do you prevent?" aren't worth an AI request
        spec = self._spec
        same_utterance = spec is not None and spec["t_start"] == t_start
        if same_utterance:
            if same_question(spec["text"], text):
                return  # already answering this
            if kind == "end" and similar_wording(spec["text"], text):
                return  # same question, a word heard differently
            if kind == "talking":
                return  # at most one early guess while they're still talking
            if kind == "pause" and (spec.get("n", 1) >= 3
                                    or len(_words(text)) - len(_words(spec["text"])) < 2):
                return  # not meaningfully longer, or enough guesses for one utterance
            # kind == "end": they've stopped talking - always answer the complete question
        prefix = spec.get("prefix", "") if same_utterance else self._chain_prefix(t_start)
        prev_aid = spec.get("aid") if same_utterance else (self._last_auto_aid if prefix else None)
        n = spec.get("n", 1) + 1 if same_utterance else 1
        q = f"{prefix} {text}".strip()
        self._spec = {"t_start": t_start, "text": text, "prefix": prefix, "n": n, "kind": kind, "covered": n_samples}
        self._last_q_text, self._last_q_time = q, time.time()
        # a longer version of the same utterance doesn't cancel the earlier answer
        self._spec["aid"] = self.answer(q, auto=True, supersede=not same_utterance, refines=prev_aid,
                                        lead_in=self._lead_in(t_start))

    def _chain_prefix(self, t_start: float) -> str:
        """Multi-part questions often arrive in quick bursts: "Tell me about a time you missed
        a deadline." / "What happened?" / "And what did you learn from it?". If this new
        utterance starts within moments of the previous question part (and I haven't spoken
        in between - that clears _last_q_text), answer all the parts together instead of
        just the last fragment."""
        prev = self._last_q_text
        if prev and len(prev) < 400 and t_start - self._last_q_time < 2.5:
            return prev
        return ""

    def _lead_in(self, t_start: float) -> str:
        """What the same speaker said just before this question (same turn), e.g.
        "Our organic traffic dropped 40% after a migration." before "What would you check first?"."""
        ctx: list[str] = []
        newest = t_start
        for l in reversed(self.lines):
            if l["t"] >= t_start - 0.05:
                continue  # this utterance or later
            # stop at my reply, at a gap, or at an earlier question (already answered -
            # including it makes the AI answer the old question instead of this one)
            if l["speaker"] == "me" or newest - l["t"] > 12 or is_question(l["text"]) or "?" in l["text"]:
                break
            ctx.insert(0, l["text"])
            newest = l["t"]
            if len(ctx) >= 2:
                break
        return " ".join(ctx)

    def _on_speech_start(self, source: str) -> None:
        # The other side started talking: make sure the AI connection is warm by the time they finish.
        if source == "them":
            prewarm()

    def _verify_ai(self) -> None:
        """Check the active AI account answers (switches to a working model if needed)."""
        if not config.active_account():
            self._status(self.status + " · ⚠ no AI account (Settings)")
            return
        info: dict = {}
        try:
            "".join(stream_resilient("Reply with exactly: OK", "Ping", max_tokens=10, info=info))
            if info.get("fallback"):
                self._status(f"{self.status} · AI switched to {info['model']}")
                self.emit({"type": "accounts_changed"})
        except Exception as e:
            msg = str(e) if isinstance(e, LLMError) else friendly_error(e)
            self._status(f"{self.status} · ⚠ AI: {msg}")

    # ---------- answers ----------
    def _recent_transcript(self, current_t: float | None = None, mark_answered: bool = True) -> str:
        cutoff = time.time() - 60 * float(config.get("context_minutes", 6))
        rows = [l for l in self.lines if l["t"] >= cutoff] or self.lines[-30:]
        answered = (self._answered_t - {current_t}) if mark_answered else set()
        # Mark questions the copilot already answered, so the AI doesn't drift back to them
        # when two questions come back-to-back.
        return "\n".join(f"{'Me' if l['speaker'] == 'me' else 'Them'}: {l['text']}"
                         + (" [already answered]" if l["t"] in answered else "") for l in rows)

    def answer(self, question: str | None = None, auto: bool = False, supersede: bool = True,
               refines: int | None = None, lead_in: str = "") -> int:
        """supersede: a brand-new question cancels older automatic answers still streaming.
        refines: id of an earlier answer to a partial version of this same question
        (the UI marks that one as an early guess)."""
        aid = next(self._answer_ids)
        utt_t = self._spec["t_start"] if (auto and self._spec) else None
        if utt_t is not None:
            self._answered_t.add(utt_t)
        if auto and supersede:
            self._auto_gen += 1
        if auto:
            self._last_auto_aid = aid
        gen = self._auto_gen
        threading.Thread(target=self._answer_worker, args=(aid, question, auto, gen, refines, lead_in, utt_t),
                         daemon=True).start()
        return aid

    def answer_now(self) -> int:
        """Hotkey / button: answer whatever was just asked (or suggest what to say)."""
        return self.answer(None, auto=False)

    def _answer_worker(self, aid: int, question: str | None, auto: bool, gen: int,
                       refines: int | None = None, lead_in: str = "", utt_t: float | None = None) -> None:
        # "Answer now" (no question given) is about the newest thing they said, even if an answer
        # was already suggested - so don't mark lines as answered, or the AI skips back to an
        # older, unanswered fragment.
        live = (self._recent_transcript(utt_t, mark_answered=question is not None) if self.lines else "")
        shown_q = question or "What should I say next?"
        _trace(f"answer #{aid} start ({'auto' if auto else 'manual'}): {shown_q}")
        self.emit({"type": "answer_start", "id": aid, "question": shown_q, "auto": auto, "refines": refines})
        try:
            query = f"{lead_in} {question}".strip() if question else "\n".join(l["text"] for l in self.lines[-4:])
            snippets = []
            t_mem = time.time()
            try:
                snippets = memory.search(query, k=int(config.get("memory_results", 6)),
                                         exclude_meeting=self.meeting_id if self.running else None)
            except Exception:
                pass
            _trace(f"answer #{aid} memory search {1000 * (time.time() - t_mem):.0f} ms")
            mem = "\n\n".join(f"[{s['kind']} · {s['label']}]\n{s['text']}" for s in snippets) or "(none)"
            parts = [f"<memory>\n{mem}\n</memory>"]
            if live:
                parts.append(f"<live_transcript meeting=\"{self.meeting_title}\">\n{live}\n</live_transcript>")
            if question:
                if self.running:
                    if lead_in:
                        parts.append(f"What they said right before asking (the question builds on this):\n{lead_in}")
                    parts.append(
                        f"The question I need to answer RIGHT NOW:\n{question}\n\n"
                        "Answer ONLY this question (words like 'that' or 'it' refer to what they said right "
                        "before it). Earlier questions in the transcript were already handled - don't repeat "
                        "or re-answer them, and don't carry details from earlier questions (sizes, numbers, "
                        "sites) into this answer unless this question clearly refers back to them.")
                else:
                    parts.append(f"My question (I'm not in a meeting right now, answer from memory):\n{question}")
            else:
                parts.append("Look at the END of the live transcript. Answer the most recent thing the other "
                             "person asked or raised (their latest 'Them' lines), even if an answer was already "
                             "suggested: give a fresh, better one. If their last few lines are parts of one "
                             "question (e.g. '...a time you disagreed.' / 'What happened?'), answer all the parts "
                             "together. If they haven't asked anything, suggest what I should say next. Start "
                             "with the question in one short line prefixed 'Q:'.")
            mode = current_mode()
            system = SYSTEM_PROMPT.format(mode_rules=MODE_RULES[mode],
                                          profile=config.get("profile") or "(not provided)",
                                          style=config.get(f"style_{mode}") or "")
            full = []
            info: dict = {}
            for delta in stream_resilient(system, "\n\n".join(parts), info=info):
                if auto and gen != self._auto_gen:  # a newer question superseded this one
                    self.emit({"type": "answer_end", "id": aid, "superseded": True})
                    return
                if not full:
                    _trace(f"answer #{aid} first words [{info.get('model')}]")
                full.append(delta)
                self.emit({"type": "answer_delta", "id": aid, "delta": delta})
            text = "".join(full)
            _trace(f"answer #{aid} done: {text.strip()[:200]!r}")
            note = quota_notice()
            if note and note.split(" (")[0] != getattr(self, "_last_quota_note", ""):
                self._last_quota_note = note.split(" (")[0]
                self._status(f"⚠ {note} - using {info.get('model')} meanwhile (may be slower)")
            memory.add_qa(self.meeting_id if self.running else None, shown_q, text)
            self.emit({"type": "answer_end", "id": aid,
                       "sources": [f"{s['kind']} · {s['label']}" for s in snippets],
                       "account": info.get("account"), "model": info.get("model"),
                       "fallback": info.get("fallback", False)})
        except Exception as e:
            msg = str(e) if isinstance(e, LLMError) else friendly_error(e)
            self.emit({"type": "answer_end", "id": aid, "error": msg})


assistant = Assistant()
