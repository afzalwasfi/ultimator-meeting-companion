"""Global hotkeys (work even when the meeting app has focus), via Windows' own RegisterHotKey.

(pynput's GlobalHotKeys missed Ctrl+Alt combos: with Ctrl+Alt held, Windows reports letter
keys without a character, so "<ctrl>+<alt>+h" never matched.)
"""
from __future__ import annotations

import ctypes
import threading
from ctypes import wintypes

from . import window
from .assistant import assistant
from .config import config

MODS = {"ctrl": 0x2, "control": 0x2, "alt": 0x1, "shift": 0x4, "win": 0x8, "cmd": 0x8}
MOD_NOREPEAT = 0x4000
NAMED = {"space": 0x20, "enter": 0x0D, "return": 0x0D, "tab": 0x09, "esc": 0x1B, "escape": 0x1B,
         "backspace": 0x08, "insert": 0x2D, "delete": 0x2E, "home": 0x24, "end": 0x23,
         "page_up": 0x21, "page_down": 0x22, "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
         **{f"f{i}": 0x6F + i for i in range(1, 25)}}
WM_HOTKEY = 0x0312
_thread: threading.Thread | None = None


def parse(spec: str) -> tuple[int, int]:
    """'<ctrl>+<alt>+h' / 'ctrl+alt+space' -> (modifiers, virtual-key code)."""
    mods, vk = 0, None
    for part in (spec or "").lower().replace(" ", "").split("+"):
        name = part.strip("<>")
        if not name:
            continue
        if name in MODS:
            mods |= MODS[name]
        elif name in NAMED:
            vk = NAMED[name]
        elif len(name) == 1 and name.isalnum():
            vk = ord(name.upper())
        else:
            raise ValueError(f"unknown key '{part}' in hotkey '{spec}'")
    if vk is None:
        raise ValueError(f"hotkey '{spec}' has no main key")
    return mods, vk


def start() -> str | None:
    """Register the hotkeys on a small thread with its own message loop. Returns an error
    message (e.g. a combo already taken by another app) or None."""
    global _thread
    actions = [(config.get("hotkey_answer"), assistant.answer_now),
               (config.get("hotkey_toggle_window"), window.toggle)]
    errors: list[str] = []
    ready = threading.Event()

    def loop():
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        callbacks = {}
        for i, (spec, fn) in enumerate(actions, start=1):
            if not spec:
                continue
            try:
                mods, vk = parse(spec)
            except ValueError as e:
                errors.append(str(e))
                continue
            if u32.RegisterHotKey(None, i, mods | MOD_NOREPEAT, vk):
                callbacks[i] = fn
            else:
                errors.append(f"hotkey {spec} is already used by another app (change it in Settings)")
        ready.set()
        msg = wintypes.MSG()
        while u32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == WM_HOTKEY and msg.wParam in callbacks:
                threading.Thread(target=callbacks[msg.wParam], daemon=True).start()

    _thread = threading.Thread(target=loop, name="hotkeys", daemon=True)
    _thread.start()
    ready.wait(2.0)
    return "; ".join(errors) or None
