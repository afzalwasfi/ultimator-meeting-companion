"""Settings + AI account management.

Settings live in data/config.json. API keys are stored in Windows Credential
Manager via `keyring` (never in the JSON file), keyed by account id.
"""
from __future__ import annotations

import copy
import json
import os
import sys
import threading
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Installed (packaged) build: the program folder is read-only territory, so keep
# meetings/settings in the user's AppData. They survive app updates and reinstalls.
FROZEN = bool(getattr(sys, "frozen", False))
if FROZEN:
    DATA_DIR = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "Ultimator Meeting Companion" / "data"
else:
    DATA_DIR = ROOT / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)
# Speech/embedding models shipped inside the installed app (absent when running from source,
# where they're downloaded on first use instead).
MODELS_DIR = ROOT / "models"


def bundled_model(kind: str, name: str) -> str | None:
    """Path of a model packaged with the app, e.g. bundled_model('whisper', 'base.en')."""
    p = MODELS_DIR / kind / name
    return str(p) if p.is_dir() else None
CONFIG_PATH = DATA_DIR / "config.json"
KEYRING_SERVICE = "MeetingCopilot"

PROVIDERS = {
    "anthropic": "Claude (Anthropic)",
    "openai": "ChatGPT (OpenAI)",
    "gemini": "Gemini (Google)",
    "openai_compatible": "OpenAI-compatible (Ollama, LM Studio, OpenRouter, ...)",
}

DEFAULTS = {
    "accounts": [],
    "active_account": None,
    # Speech-to-text (local). On a laptop CPU, base.en is the sweet spot;
    # small.en is more accurate but slower. Use "base"/"small" for non-English.
    "whisper_model": "base.en",
    "whisper_device": "cpu",
    "whisper_compute_type": "int8",
    "language": "en",
    "capture_system": True,   # what the other people say (speaker/headset output)
    "capture_mic": True,      # what you say
    "mic_device_index": None,  # None = Windows default mic
    "echo_guard": True,       # drop "me" lines that are just speaker echo (if not on headphones)
    "vocabulary": "",         # names / jargon to help speech recognition, comma separated
    "auto_answer": True,      # suggest answers automatically when a question is detected
    "partial_while_talking": True,  # early guess while they're still talking (~1 extra AI request/question)
    "partial_pause_s": 0.08,  # pause length that triggers an early "is it a question yet?" check
    "context_minutes": 6,     # how much live transcript to send with each request
    "memory_results": 6,      # how many past-meeting snippets to pull in
    "profile": "",            # about you: role, company, products, how you like to answer
    # Live-tab mode: "interview" (I'm the candidate) or "casual" (everyday chats & calls)
    "mode": "casual",
    "style_interview": (
        "Something I can say out loud right now, as the candidate: a direct 1-2 sentence answer first, "
        "then up to 3 short bullets (a concrete example, the result or number, why it fits this role). "
        "Confident, warm, first person. No preamble."
    ),
    "style_casual": (
        "Something natural I can say right now: 1-2 short, friendly sentences in my own voice, "
        "plus an optional follow-up question to keep the conversation going. "
        "No bullet points unless I need specific facts. No preamble."
    ),
    "hotkey_answer": "<ctrl>+<alt>+<space>",
    "hotkey_toggle_window": "<ctrl>+<alt>+h",
    "hide_from_screen_share": True,
    "hide_taskbar_icon": True,  # while hidden from sharing: no taskbar button / Alt+Tab entry either
    "always_on_top": True,
}

_lock = threading.RLock()


def _keyring():
    try:
        import keyring  # noqa: WPS433
        return keyring
    except Exception:  # pragma: no cover
        return None


class Config:
    def __init__(self) -> None:
        self.data: dict = copy.deepcopy(DEFAULTS)
        self.load()

    # ---------- persistence ----------
    def load(self) -> None:
        with _lock:
            if CONFIG_PATH.exists():
                try:
                    saved = json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))
                    self.data = {**copy.deepcopy(DEFAULTS), **saved}
                except Exception:
                    self.data = copy.deepcopy(DEFAULTS)
            else:
                self.data = copy.deepcopy(DEFAULTS)
                self.save()

    def save(self) -> None:
        with _lock:
            tmp = CONFIG_PATH.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, indent=2), encoding="utf-8")
            tmp.replace(CONFIG_PATH)

    def get(self, key, default=None):
        return self.data.get(key, default)

    def update(self, values: dict) -> None:
        with _lock:
            for k, v in values.items():
                if k in DEFAULTS and k not in ("accounts", "active_account"):
                    self.data[k] = v
            self.save()

    # ---------- accounts ----------
    def accounts(self) -> list[dict]:
        out = []
        for a in self.data.get("accounts", []):
            out.append({**a, "has_key": bool(self.get_api_key(a["id"]))})
        return out

    def account(self, account_id: str | None) -> dict | None:
        for a in self.data.get("accounts", []):
            if a["id"] == account_id:
                return a
        return None

    def active_account(self) -> dict | None:
        acc = self.account(self.data.get("active_account"))
        if acc is None and self.data.get("accounts"):
            acc = self.data["accounts"][0]
        return acc

    def upsert_account(self, payload: dict) -> dict:
        provider = payload.get("provider")
        if provider not in PROVIDERS:
            raise ValueError(f"Unknown provider: {provider}")
        with _lock:
            acc_id = payload.get("id") or uuid.uuid4().hex[:12]
            existing = self.account(acc_id)
            acc = {
                "id": acc_id,
                "label": (payload.get("label") or PROVIDERS[provider]).strip(),
                "provider": provider,
                "model": (payload.get("model") or "").strip(),
                "base_url": (payload.get("base_url") or "").strip(),
            }
            if "working" in payload:
                acc["working"] = list(payload["working"] or [])
            key = payload.get("api_key")
            if key:  # empty = keep existing key
                self.set_api_key(acc_id, key.strip())
            if existing:
                existing.update(acc)
            else:
                self.data.setdefault("accounts", []).append(acc)
            if not self.data.get("active_account"):
                self.data["active_account"] = acc_id
            self.save()
            return acc

    def set_account_fields(self, account_id: str, **fields) -> None:
        with _lock:
            acc = self.account(account_id)
            if acc is not None:
                acc.update(fields)
                self.save()

    def delete_account(self, account_id: str) -> None:
        with _lock:
            self.data["accounts"] = [a for a in self.data.get("accounts", []) if a["id"] != account_id]
            if self.data.get("active_account") == account_id:
                self.data["active_account"] = self.data["accounts"][0]["id"] if self.data["accounts"] else None
            self.save()
        kr = _keyring()
        if kr:
            try:
                kr.delete_password(KEYRING_SERVICE, account_id)
            except Exception:
                pass

    def reset(self) -> None:
        """Back to first-launch state: default settings, no accounts, saved API keys removed."""
        kr = _keyring()
        with _lock:
            for a in self.data.get("accounts", []):
                if kr:
                    try:
                        kr.delete_password(KEYRING_SERVICE, a["id"])
                    except Exception:
                        pass
            self.data = copy.deepcopy(DEFAULTS)
            self.save()

    def set_active(self, account_id: str) -> None:
        if not self.account(account_id):
            raise ValueError("No such account")
        with _lock:
            self.data["active_account"] = account_id
            self.save()

    # ---------- secrets ----------
    def set_api_key(self, account_id: str, key: str) -> None:
        kr = _keyring()
        if kr is None:
            raise RuntimeError("keyring is not available; cannot store API key securely")
        kr.set_password(KEYRING_SERVICE, account_id, key)

    def get_api_key(self, account_id: str) -> str | None:
        kr = _keyring()
        if kr is None:
            return None
        try:
            return kr.get_password(KEYRING_SERVICE, account_id)
        except Exception:
            return None


config = Config()
