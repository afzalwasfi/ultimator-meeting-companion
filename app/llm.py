"""One interface over several AI providers, with automatic model selection.

Every provider implements:
    stream(system, user) -> Iterator[str]   # token stream
    list_models() -> list[str]

On top of that:
    auto_select(...)      tests the most suitable models in parallel and picks
                          the best one that actually answers (and answers fast).
    stream_resilient(...) streams from the account's model and silently falls
                          back to the next working model if it's retired,
                          overloaded, out of quota or timing out.
"""
from __future__ import annotations

import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Iterator

from .config import DATA_DIR, config

DEFAULT_MODELS = {"anthropic": "claude-sonnet-5-5"}
LIVE_TIMEOUT = 25      # seconds of silence before a live request counts as failed
SUMMARY_TIMEOUT = 120
PROBE_TIMEOUT = 8      # a model that can't say "OK" in 8s is useless for live answers anyway

_SKIP = {
    "gemini": ("image", "tts", "audio", "live", "embedding", "deep-research", "antigravity",
               "nano-banana", "veo", "imagen", "robotics", "computer-use", "aqa", "learnlm"),
    "openai": ("embedding", "tts", "whisper", "dall-e", "moderation", "audio", "realtime", "image",
               "transcribe", "davinci", "babbage", "search", "sora", "codex", "instruct",
               "deep-research", "computer-use"),
    "anthropic": (),
    "openai_compatible": ("embed",),
}


class LLMError(RuntimeError):
    pass


# ---------------------------------------------------------------- errors
def classify(exc: Exception | None) -> str:
    """auth | gone | busy | other"""
    if exc is None:
        return "other"
    msg = f"{type(exc).__name__} {exc}".lower()
    if any(s in msg for s in ("401", "unauthorized", "invalid api key", "api_key_invalid", "incorrect api key",
                              "invalid x-api-key", "api key not valid", "permission_denied", "authentication")):
        return "auth"
    if any(s in msg for s in ("404", "not_found", "not found", "no longer available", "does not exist",
                              "model_not_found", "invalid_argument", "400", "not supported")):
        return "gone"
    if any(s in msg for s in ("429", "500", "502", "503", "504", "529", "overloaded", "unavailable",
                              "resource_exhausted", "timed out", "timeout", "high demand", "rate limit",
                              "quota", "connection")):
        return "busy"
    return "other"


def friendly_error(exc: Exception) -> str:
    kind = classify(exc)
    if kind == "auth":
        return "API key was rejected. Check the key for this account in Settings."
    if kind == "gone":
        return "That model isn't available for this key. Use 'Find working model' in Settings."
    if kind == "busy":
        low = str(exc).lower()
        if "quota" in low or "resource_exhausted" in low or "429" in low:
            return "This account hit its quota / rate limit. Wait a minute, or add another account."
        return "The AI service is overloaded or timed out. Try again, or switch accounts."
    return str(exc)[:400]


# ---------------------------------------------------------------- providers
class Provider:
    def __init__(self, account: dict, api_key: str | None, timeout: float = LIVE_TIMEOUT,
                 shared_http: bool = True):
        self.account = account
        self.api_key = api_key
        self.timeout = timeout
        # throwaway providers (model probes) get a private HTTP client: some SDKs close
        # the HTTP client when their client object is garbage-collected
        self.shared_http = shared_http
        self.model = account.get("model") or DEFAULT_MODELS.get(account["provider"], "")

    def stream(self, system: str, user: str, max_tokens: int = 700, fast: bool = True) -> Iterator[str]:
        raise NotImplementedError

    def complete(self, system: str, user: str, max_tokens: int = 2000) -> str:
        return "".join(self.stream(system, user, max_tokens=max_tokens, fast=False))

    def list_models(self) -> list[str]:
        raise NotImplementedError


_HTTP: dict[float, object] = {}
_HTTP_LOCK = threading.Lock()


def _http(timeout: float, shared: bool = True):
    """HTTP client that keeps connections open for minutes, so a live answer
    doesn't pay for a fresh TLS handshake. Shared across models (same host),
    so warming one model's connection warms them all."""
    import httpx

    def new():
        return httpx.Client(timeout=timeout, limits=httpx.Limits(max_keepalive_connections=16,
                                                                 keepalive_expiry=600))
    if not shared:
        return new()
    with _HTTP_LOCK:
        if timeout not in _HTTP:
            _HTTP[timeout] = new()
        return _HTTP[timeout]


class AnthropicProvider(Provider):
    def _client(self):
        if getattr(self, "_c", None) is None:
            import anthropic
            self._c = anthropic.Anthropic(api_key=self.api_key, timeout=self.timeout, max_retries=1,
                                          http_client=_http(self.timeout, self.shared_http))
        return self._c

    def prewarm(self):
        self._client().models.retrieve(self.model)

    def stream(self, system, user, max_tokens=700, fast=True):
        with self._client().messages.stream(
            model=self.model, max_tokens=max_tokens, system=system,
            messages=[{"role": "user", "content": user}],
        ) as s:
            for text in s.text_stream:
                yield text

    def list_models(self):
        return [m.id for m in self._client().models.list(limit=100)]


class OpenAIProvider(Provider):
    # Reasoning models think before answering by default; for live answers ask for
    # the least reasoning the model accepts. Learned per model, then cached.
    _effort: dict[str, str] = {}
    _EFFORTS = ("none", "minimal", "low", "default")

    def _client(self):
        if getattr(self, "_c", None) is None:
            from openai import OpenAI
            base_url = self.account.get("base_url") or None
            key = self.api_key or ("not-needed" if base_url else None)
            self._c = OpenAI(api_key=key, base_url=base_url, timeout=self.timeout, max_retries=1,
                             http_client=_http(self.timeout, self.shared_http))
        return self._c

    def prewarm(self):
        if not self.account.get("base_url"):
            self._client().models.retrieve(self.model)

    def stream(self, system, user, max_tokens=700, fast=True):
        # max_tokens intentionally not sent: newer OpenAI models reject it.
        if not fast or self.account["provider"] != "openai":
            efforts = ["default"]
        else:
            known = self._effort.get(self.model)
            efforts = [known] if known else list(self._EFFORTS)
        last = None
        for effort in efforts:
            extra = {} if effort == "default" else {"reasoning_effort": effort}
            started = False
            try:
                resp = self._client().chat.completions.create(
                    model=self.model,
                    messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
                    stream=True, **extra,
                )
                for chunk in resp:
                    if chunk.choices and chunk.choices[0].delta and chunk.choices[0].delta.content:
                        started = True
                        yield chunk.choices[0].delta.content
                if fast:
                    self._effort[self.model] = effort
                return
            except Exception as e:
                if started or "400" not in str(e):
                    raise
                last = e
        raise last

    def list_models(self):
        return [m.id for m in self._client().models.list()]


class GeminiProvider(Provider):
    # Per-model "thinking" setting that the model accepts. Low thinking makes
    # live answers ~4x faster on flash models (measured 4.3s -> 1.0s).
    _think_mode: dict[str, str] = {}
    _MODES = ("low", "budget0", "default")

    def _client(self):
        # keep a reference: google-genai closes its HTTP client when the Client is garbage-collected
        if getattr(self, "_c", None) is None:
            from google import genai
            self._c = genai.Client(api_key=self.api_key, http_options={
                "timeout": int(self.timeout * 1000), "httpx_client": _http(self.timeout, self.shared_http)})
        return self._c

    def prewarm(self):
        self._client().models.get(model=self.model)

    def _config(self, system: str, mode: str):
        from google.genai import types
        think = None
        if mode == "low":
            think = types.ThinkingConfig(thinking_level="low")
        elif mode == "budget0":
            think = types.ThinkingConfig(thinking_budget=0)
        return types.GenerateContentConfig(system_instruction=system, thinking_config=think)

    def stream(self, system, user, max_tokens=700, fast=True):
        if not fast:
            modes = ["default"]
        else:
            known = self._think_mode.get(self.model)
            modes = [known] if known else list(self._MODES)
        last = None
        for mode in modes:
            started = False
            try:
                for chunk in self._client().models.generate_content_stream(
                    model=self.model, contents=user, config=self._config(system, mode)
                ):
                    text = getattr(chunk, "text", None)
                    if text:
                        started = True
                        yield text
                if fast:
                    self._think_mode[self.model] = mode
                return
            except Exception as e:
                # only retry with another thinking mode if the model rejected the setting
                if started or "invalid_argument" not in str(e).lower() and "400" not in str(e):
                    raise
                last = e
        raise last

    def list_models(self):
        out = []
        for m in self._client().models.list():
            actions = getattr(m, "supported_actions", None) or []
            if actions and "generateContent" not in actions:
                continue
            out.append((m.name or "").removeprefix("models/"))
        return out


_CLASSES = {
    "anthropic": AnthropicProvider,
    "openai": OpenAIProvider,
    "openai_compatible": OpenAIProvider,
    "gemini": GeminiProvider,
}


_cache: dict[tuple, Provider] = {}
_cache_lock = threading.Lock()


def make_provider(account: dict, api_key: str | None, model: str | None = None,
                  timeout: float = LIVE_TIMEOUT, cached: bool = True) -> Provider:
    """Providers are cached so their open HTTPS connections are reused between answers."""
    acc = dict(account)
    if model:
        acc["model"] = model
    if not cached:
        return _CLASSES[acc["provider"]](acc, api_key, timeout, shared_http=False)
    key = (acc["id"], acc["provider"], acc.get("model"), acc.get("base_url"), api_key, timeout)
    with _cache_lock:
        p = _cache.get(key)
        if p is None:
            p = _cache[key] = _CLASSES[acc["provider"]](acc, api_key, timeout)
        p.account = acc
        return p


_last_warm = 0.0


def prewarm(account: dict | None = None, min_interval: float = 30.0) -> None:
    """Open/refresh the HTTPS connection to the AI service in the background
    (a free metadata request, no tokens), so the next answer starts instantly."""
    global _last_warm
    if time.time() - _last_warm < min_interval:
        return
    _last_warm = time.time()

    def run():
        try:
            acc = account or config.active_account()
            if not acc:
                return
            p = make_provider(acc, config.get_api_key(acc["id"]))
            if p.model and hasattr(p, "prewarm"):
                p.prewarm()
        except Exception:
            pass

    threading.Thread(target=run, daemon=True).start()


def _key_for(account: dict) -> str | None:
    key = config.get_api_key(account["id"])
    if not key and account["provider"] != "openai_compatible":
        raise LLMError(f"Account '{account['label']}' has no API key. Add it in Settings.")
    return key


def get_provider(account: dict | None = None) -> Provider:
    account = account or config.active_account()
    if not account:
        raise LLMError("No AI account set up yet. Open Settings and add Claude, ChatGPT or Gemini.")
    prov = make_provider(account, _key_for(account))
    if not prov.model:
        raise LLMError(f"Account '{account['label']}' has no model selected. Use 'Find working model' in Settings.")
    return prov


# ---------------------------------------------------------------- model ranking
def _version(name: str) -> tuple[int, int]:
    nums = [int(x) for x in re.findall(r"\d+", name) if len(x) <= 3][:2]
    nums += [0] * (2 - len(nums))
    return nums[0], nums[1]


def _family(provider: str, n: str) -> int:
    if provider == "gemini":
        if "flash" in n and "lite" not in n:
            return 0
        if "lite" in n:
            return 1
        if "pro" in n:
            return 2
        return 3 if n.startswith("gemini") else 4
    if provider == "anthropic":
        for i, fam in enumerate(("sonnet", "haiku", "opus")):
            if fam in n:
                return i
        return 3
    if provider == "openai":
        if "chat-latest" in n:
            return 0
        if re.match(r"gpt-\d", n):
            return 1 if "mini" in n else 3 if "nano" in n else 2
        return 4 if re.match(r"o\d", n) else 5
    return 0


def rank_models(provider: str, models: list[str]) -> list[str]:
    """Most suitable models for live meeting answers first (fast, capable, current)."""
    keep = [m for m in models if not any(s in m.lower() for s in _SKIP.get(provider, ()))]
    if provider == "openai_compatible":
        return keep

    def key(m: str):
        low = m.lower()
        major, minor = _version(low)
        preview = 1 if re.search(r"preview|exp", low) else 0
        return (_family(provider, low), preview, -major, -minor, low)

    return sorted(dict.fromkeys(keep), key=key)


# ---------------------------------------------------------------- auto select
def _probe(account: dict, key: str | None, model: str) -> dict:
    t = time.time()
    try:
        p = make_provider(account, key, model, timeout=PROBE_TIMEOUT, cached=False)
        text = "".join(p.stream("Reply with exactly: OK", "Ping", max_tokens=16))
        return {"model": model, "ok": True, "secs": round(time.time() - t, 2), "reply": text.strip()[:20]}
    except Exception as e:
        return {"model": model, "ok": False, "secs": round(time.time() - t, 2),
                "kind": classify(e), "error": friendly_error(e), "raw": str(e)[:300]}


def auto_select(account: dict, key: str | None, max_probes: int = 16) -> dict:
    """List the account's models, test the best candidates, return the best one that works.

    Preference order comes from rank_models(); among models that work, the
    highest-ranked one that answered within 5s wins (fallback: the fastest).
    """
    lister = make_provider(account, key, model="x", timeout=PROBE_TIMEOUT, cached=False)
    try:
        models = lister.list_models()
    except Exception as e:
        raise LLMError(friendly_error(e))
    cands = rank_models(account["provider"], models)
    if not cands:
        raise LLMError("No chat models are available for this key.")

    results: dict[str, dict] = {}
    queue = list(cands)
    sequential = account["provider"] == "openai_compatible"  # local servers: don't load many models at once
    batch = 1 if sequential else 8
    while queue and len(results) < max_probes:
        todo, queue = queue[:batch], queue[batch:]
        if sequential:
            res = [_probe(account, key, todo[0])]
        else:
            with ThreadPoolExecutor(max_workers=len(todo)) as ex:
                res = list(ex.map(lambda m: _probe(account, key, m), todo))
        for r in res:
            results[r["model"]] = r
            # Google says which model replaces a retired one - try that next
            hint = re.search(r"use models/([\w.\-]+)", r.get("raw", ""))
            if hint and hint.group(1) not in results and hint.group(1) in cands:
                queue.insert(0, hint.group(1))
        if all(r.get("kind") == "auth" for r in res):
            raise LLMError("API key was rejected. Check the key.")
        if any(r["ok"] for r in results.values()):
            break

    ordered = [results[m] for m in cands if m in results]
    working = [r for r in ordered if r["ok"]]
    if not working:
        reasons = {r["error"] for r in ordered}
        raise LLMError("None of the models answered. " + " / ".join(sorted(reasons))[:400])
    quick = [r for r in working if r["secs"] <= 5]
    best = quick[0] if quick else min(working, key=lambda r: r["secs"])
    return {
        "model": best["model"],
        "secs": best["secs"],
        "working": [r["model"] for r in working],
        "models": cands,
        "results": [{k: v for k, v in r.items() if k != "raw"} for r in ordered],
    }


def auto_select_account(account_id: str) -> dict:
    """Run auto_select for a saved account and store the result."""
    acc = config.account(account_id)
    if not acc:
        raise LLMError("No such account")
    res = auto_select(acc, config.get_api_key(account_id))
    working = [res["model"]] + [m for m in res["working"] if m != res["model"]]
    config.set_account_fields(account_id, model=res["model"], working=working)
    return res


# ---------------------------------------------------------------- resilient calls
# Time-to-first-token per model (moving average), used to try the fastest model first.
# Persisted so the app remembers which models are fast across restarts.
_SPEED_PATH = DATA_DIR / "model_speed.json"
try:
    # Cap remembered times at "neutral" on startup, so a model that was slow or out of
    # quota last session gets a fresh chance (it would otherwise never be tried again).
    _ttft: dict[str, float] = {m: min(v, 2.0) for m, v in
                               json.loads(_SPEED_PATH.read_text(encoding="utf-8")).items()}
except Exception:
    _ttft = {}
HEDGE_AFTER = (1.3, 3.0)  # start a parallel request if no text after these many seconds


def _note_ttft(model: str, secs: float) -> None:
    prev = _ttft.get(model)
    _ttft[model] = round(secs if prev is None else 0.6 * prev + 0.4 * secs, 3)
    try:
        _SPEED_PATH.write_text(json.dumps(_ttft), encoding="utf-8")
    except Exception:
        pass


# Models whose quota is used up: model -> time it can be used again.
_cooldown: dict[str, float] = {}


def reset_state() -> None:
    """Forget learned model speeds, quota cooldowns and cached clients (used by the app reset)."""
    _ttft.clear()
    _cooldown.clear()
    with _cache_lock:
        _cache.clear()
    try:
        _SPEED_PATH.unlink(missing_ok=True)
    except Exception:
        pass


def _note_quota(model: str, exc: Exception) -> None:
    """On a quota error, park the model until the provider says it resets
    (e.g. Gemini free tier: 'retry in 10h5m48s'), so we stop wasting time on it."""
    s = str(exc)
    low = s.lower()
    if not ("429" in s or "resource_exhausted" in low or "quota" in low or "rate limit" in low):
        return
    secs = 60.0
    m = re.search(r"retry in (?:(\d+)h)?(?:(\d+)m)?(?:([\d.]+)s)?", s)
    if m and any(m.groups()):
        secs = int(m.group(1) or 0) * 3600 + int(m.group(2) or 0) * 60 + float(m.group(3) or 0)
    elif "per day" in low:
        secs = 3600.0
    _cooldown[model] = time.time() + min(max(secs, 20.0), 24 * 3600)


def quota_notice() -> str:
    """Human-readable note about models currently out of quota ('' if none)."""
    now = time.time()
    parked = {m: t for m, t in _cooldown.items() if t > now}
    if not parked:
        return ""
    parts = []
    for m, t in parked.items():
        left = t - now
        when = f"{int(left // 3600)}h {int(left % 3600 // 60)}m" if left >= 3600 else f"{int(left // 60) + 1} min"
        parts.append(f"{m} quota used up (back in {when})")
    return "; ".join(parts)


def _plan_attempts(ranked: list[str]) -> tuple[list[str], int]:
    """Which models to send the question to, in order. Hedges go to models that are
    known to be fast (re-using the fastest one if the backups are slow); slow models
    are only used if the fast ones error out. Returns (attempts, number_of_timed_hedges)."""
    now = time.time()
    ranked = [m for m in ranked if _cooldown.get(m, 0) <= now] or ranked  # skip models out of quota
    best = min((_ttft[m] for m in ranked if m in _ttft), default=None)
    fast = [m for m in ranked if best is None or m not in _ttft or _ttft[m] <= max(2.5, 1.8 * best)]
    slow = [m for m in ranked if m not in fast]
    timed = (fast * (len(HEDGE_AFTER) + 1))[: len(HEDGE_AFTER) + 1]
    return timed + slow, len(timed)


def _race(account: dict, key: str | None, models: list[str], system: str, user: str,
          max_tokens: int, info: dict) -> Iterator[str]:
    """Hedged streaming: ask the first model; if it hasn't produced text after
    HEDGE_AFTER[i] seconds (or fails), ask the next one in parallel. Stream from
    whichever answers first, abandon the rest. Cuts the long-tail delays that
    busy AI services have."""
    import queue as _q

    attempts, n_timed = _plan_attempts(models)
    primary_gone = False
    events: _q.Queue = _q.Queue()
    lock = threading.Lock()
    state = {"winner": None}
    t0 = time.time()

    def worker(idx: int, model: str) -> None:
        gen = None
        try:
            gen = make_provider(account, key, model, timeout=LIVE_TIMEOUT).stream(system, user, max_tokens, True)
            for tok in gen:
                with lock:
                    if state["winner"] is None:
                        state["winner"] = idx
                if state["winner"] != idx:
                    return  # another request won; drop this one
                events.put(("tok", idx, tok))
            events.put(("done", idx, None))
        except Exception as e:
            events.put(("err", idx, e))
        finally:
            if gen is not None:
                try:
                    gen.close()
                except Exception:
                    pass

    launched, failed, last_err = 0, set(), None
    launch_times: list[float] = []

    def launch() -> None:
        nonlocal launched
        launch_times.append(time.time())
        threading.Thread(target=worker, args=(launched, attempts[launched]), daemon=True).start()
        launched += 1

    launch()
    first = True
    while True:
        wait = None
        if state["winner"] is None and launched < n_timed:
            wait = max(0.0, t0 + HEDGE_AFTER[launched - 1] - time.time())
        try:
            kind, idx, payload = events.get(timeout=wait)
        except _q.Empty:
            launch()  # nothing yet: hedge with the next model
            continue
        if kind == "tok" and idx == state["winner"]:
            if first:
                first = False
                _note_ttft(attempts[idx], time.time() - launch_times[idx])
                info["model"] = attempts[idx]
                if primary_gone:  # configured model is retired: switch to the one that answered
                    config.set_account_fields(account["id"], model=attempts[idx])
            yield payload
        elif kind == "done" and idx == state["winner"]:
            return
        elif kind == "err":
            if idx == state["winner"]:
                raise payload  # failed mid-answer
            failed.add(idx)
            last_err = payload
            _note_quota(attempts[idx], payload)
            if attempts[idx] not in _cooldown:
                # push failing models down the order - moderately, so one hiccup isn't a life sentence
                _note_ttft(attempts[idx], 5.0)
            if classify(payload) == "gone":
                primary_gone = primary_gone or attempts[idx] == account.get("model")
                config.set_account_fields(account["id"], working=[
                    w for w in account.get("working", []) if w != attempts[idx]])
            if classify(payload) == "auth":
                raise payload
            if state["winner"] is None:
                if launched < len(attempts):
                    launch()  # failed fast: try the next one right away
                elif len(failed) >= launched:
                    raise last_err


def stream_resilient(system: str, user: str, account: dict | None = None, max_tokens: int = 700,
                     fast: bool = True, info: dict | None = None) -> Iterator[str]:
    """Stream an answer; if the model is slow or fails before producing text, use
    the account's other known-working models. Retired models are replaced permanently."""
    info = info if info is not None else {}
    account = account or config.active_account()
    if not account:
        raise LLMError("No AI account set up yet. Open Settings and add Claude, ChatGPT or Gemini.")
    key = _key_for(account)
    primary = account.get("model") or DEFAULT_MODELS.get(account["provider"], "")
    order = [m for m in dict.fromkeys([primary, *account.get("working", [])]) if m][:4]
    timeout = LIVE_TIMEOUT if fast else SUMMARY_TIMEOUT
    info["account"] = account["label"]

    if fast:
        # fastest-so-far first (unknown models keep their configured order)
        ranked = sorted(order, key=lambda m: _ttft.get(m, 2.5 + order.index(m) * 0.01))
        try:
            yield from _race(account, key, ranked, system, user, max_tokens, info)
            info["fallback"] = info.get("model") != primary
            return
        except Exception as e:
            if info.get("model") or classify(e) not in ("gone", "busy"):
                raise
        # every known model failed: rediscover what works for this key, then retry once
        res = auto_select_account(account["id"])
        account = config.account(account["id"])
        yield from _race(account, key, [res["model"], *res["working"][1:2]], system, user, max_tokens, info)
        info["fallback"] = True
        return

    def attempt(models: list[str]):
        last = None
        for m in models:
            started = False
            try:
                for t in make_provider(account, key, m, timeout=timeout).stream(system, user, max_tokens, fast):
                    started = True
                    yield t
                info["model"] = m
                info["fallback"] = m != primary
                if m != primary and classify(last) == "gone":
                    config.set_account_fields(account["id"], model=m)  # primary is retired: switch for good
                return
            except Exception as e:
                if started or classify(e) == "auth":
                    raise
                last = e
                if classify(e) == "gone":
                    config.set_account_fields(
                        account["id"], working=[w for w in account.get("working", []) if w != m])
        raise last if last else LLMError("No model configured")

    try:
        yield from attempt(order)
    except Exception as e:
        if classify(e) not in ("gone", "busy") or info.get("model"):
            raise
        # every known model failed: rediscover what works for this key, then retry once
        res = auto_select_account(account["id"])
        account = config.account(account["id"])
        primary = res["model"]
        yield from attempt([res["model"]])


def complete_resilient(system: str, user: str, max_tokens: int = 2000, account: dict | None = None,
                       info: dict | None = None) -> str:
    return "".join(stream_resilient(system, user, account=account, max_tokens=max_tokens, fast=False, info=info))
