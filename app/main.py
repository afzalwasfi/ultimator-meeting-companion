"""Entry point: start the local server and open the copilot window."""
from __future__ import annotations

import argparse
import socket
import sys
import threading
import time
import webbrowser

from .config import DATA_DIR

if sys.stdout is None or sys.stderr is None:  # must happen before uvicorn/tqdm import
    _log = open(DATA_DIR / "app.log", "a", encoding="utf-8", buffering=1)
    sys.stdout = sys.stdout or _log
    sys.stderr = sys.stderr or _log

from . import window  # noqa: E402  (light: the server and AI imports load in the background)

LOADING_HTML = """<!doctype html><html><head><meta charset="utf-8"><style>
:root { color-scheme: light dark; --bg:#F4F8F8; --fg:#4B5F63; --acc:#D7263D }
@media (prefers-color-scheme: dark) { :root { --bg:#0B1315; --fg:#94A9AB } }
html,body { height:100%; margin:0; background:var(--bg); color:var(--fg);
  font:500 14px "Segoe UI Variable Text","Segoe UI",sans-serif }
body { display:flex; flex-direction:column; align-items:center; justify-content:center; gap:14px }
.dot { width:10px; height:10px; border-radius:50%; background:var(--acc); animation:p 1s infinite ease-in-out }
@keyframes p { 50% { transform:scale(1.6); opacity:.5 } }
@media (prefers-reduced-motion: reduce) { .dot { animation:none } }
</style></head><body><div class="dot"></div><div>Starting Ultimator Meeting Companion…</div></body></html>"""


def _dark_mode() -> bool:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return winreg.QueryValueEx(k, "AppsUseLightTheme")[0] == 0
    except Exception:
        return False


def _start_server() -> str:
    """Start the local API/UI server; returns the page URL (with the per-launch token)."""
    import uvicorn

    from . import hotkeys
    from .server import TOKEN, app
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.02)
    err = hotkeys.start()
    if err:
        print(err)
        from .assistant import assistant
        assistant.status = f"⚠ {err}"  # shown in the status line when the window connects
    return f"http://127.0.0.1:{port}/?token={TOKEN}"


def _free_port(preferred: int = 8765) -> int:
    for port in (preferred, 0):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
                return s.getsockname()[1]
            except OSError:
                continue
    raise RuntimeError("no free port")


def _ensure_streams() -> None:
    """pythonw.exe has no console (sys.stdout/stderr are None) - log to a file instead."""
    if sys.stdout is None or sys.stderr is None:
        log = open(DATA_DIR / "app.log", "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stdout or log
        sys.stderr = sys.stderr or log


def _preload_later() -> None:
    """Let the window finish drawing first, then load models in the background."""
    time.sleep(1.5)
    from .assistant import assistant
    if not (assistant.running or assistant.starting):
        assistant.preload()


def _selftest(report_path: str) -> int:
    """Diagnostics for the installed build: proves every part loads on this PC, offline."""
    import os
    import platform
    import traceback
    from .config import DATA_DIR, FROZEN, MODELS_DIR, bundled_model, config
    lines, ok = [], True

    def check(name, fn):
        nonlocal ok
        t = time.time()
        try:
            detail = fn()
            lines.append(f"PASS {name} ({time.time() - t:.1f}s){': ' + str(detail) if detail else ''}")
        except Exception:
            ok = False
            lines.append(f"FAIL {name}\n{traceback.format_exc()}")

    lines.append(f"frozen={FROZEN} python={platform.python_version()} exe={sys.executable}")
    lines.append(f"data={DATA_DIR} models={MODELS_DIR}")
    lines.append(f"HF_HUB_OFFLINE={os.environ.get('HF_HUB_OFFLINE')}")
    check("static UI files", lambda: [p for p in ("index.html", "app.js", "style.css", "icon.ico")
                                      if not (window.ICON_PATH.parent / p).exists()] or None)
    check("bundled whisper models", lambda: (bundled_model("whisper", "base.en"), bundled_model("whisper", "tiny.en")))

    def speech():
        from .transcriber import Transcriber
        tr = Transcriber(lambda *a: None, lambda *a: None)
        tr.load(config.get("whisper_model"), "cpu", "int8", quiet=True)
        return f"main={tr.model is not None} fast={tr.fast_model is not None}"
    check("speech-to-text (faster-whisper)", speech)

    def embed():
        from .memory import memory
        return f"dim={memory._embed(['hello'], query=True).shape[1]}"
    check("memory embeddings (fastembed)", embed)
    check("audio devices (WASAPI)", lambda: f"{len(__import__('app.audio', fromlist=['x']).list_input_devices())} inputs")
    check("API-key store (Credential Manager)", lambda: type(__import__("keyring").get_keyring()).__name__)
    check("AI SDKs", lambda: [__import__(m) and m for m in ("anthropic", "openai", "google.genai")])
    check("window toolkit (pywebview)", lambda: __import__("webview").__name__)
    lines.append("RESULT: " + ("ALL PASS" if ok else "FAILURES"))
    with open(report_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return 0 if ok else 1


def main() -> None:
    _ensure_streams()
    ap = argparse.ArgumentParser()
    ap.add_argument("--browser", action="store_true", help="open in the default browser instead of a window")
    ap.add_argument("--selftest", metavar="REPORT", help="load every component, write a report, exit")
    args = ap.parse_args()
    if args.selftest:
        sys.exit(_selftest(args.selftest))
    if not window.claim_single_instance():
        print("Already running: brought the existing window to the front.")
        return

    url = None
    if not args.browser:
        try:
            # Fast start: show the window immediately with a loading screen, and start
            # the local server (the slow imports) at the same time; then swap the page in.
            import webview
            window.set_app_id()
            x, y, ww, wh = window.default_geometry()
            w = webview.create_window(window.TITLE, html=LOADING_HTML, width=ww, height=wh, x=x, y=y,
                                      on_top=True, resizable=True, min_size=(360, 480),
                                      background_color="#0B1315" if _dark_mode() else "#F4F8F8")
            window.set_window(w)
            w.events.shown += lambda: threading.Thread(target=window.apply_with_retry, daemon=True).start()
            w.events.shown += lambda: threading.Thread(target=_preload_later, daemon=True).start()

            def boot():
                try:
                    w.load_url(_start_server())
                except Exception as e:  # show the problem instead of a blank window
                    print(f"[boot] failed: {e}", flush=True)
                    w.load_html(f"<body style='font-family:Segoe UI;padding:24px'><h3>Couldn't start</h3>"
                                f"<p>{e}</p><p>Details are in {DATA_DIR / 'app.log'}</p></body>")
            webview.start(boot)
            return
        except Exception as e:
            print(f"Desktop window unavailable ({e}); opening in browser.")
    url = _start_server()
    print(f"Ultimator Meeting Companion running at {url}")
    webbrowser.open(url)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
