# PyInstaller recipe for the standalone app (one folder, fast start - not one-file,
# which would unpack ~700 MB to a temp folder on every launch).
# Build with packaging\build_installer.bat
import os
from PyInstaller.utils.hooks import collect_all, copy_metadata

HERE = os.path.abspath(SPECPATH)
ROOT = os.path.dirname(HERE)
NAME = "Ultimator Meeting Companion"

datas = [
    (os.path.join(ROOT, "app", "static"), os.path.join("app", "static")),
    (os.path.join(HERE, "models"), "models"),
]
binaries = []
hiddenimports = [
    "app.main", "app.server", "app.assistant", "app.audio", "app.transcriber", "app.llm",
    "app.memory", "app.config", "app.window", "app.hotkeys",
    "keyring.backends.Windows", "win32ctypes.core",
    "pynput.keyboard._win32", "pynput.mouse._win32",
]
# Packages with native DLLs, data files or plugin/entry-point loading that
# PyInstaller can't see by static analysis alone.
for pkg in ("webview", "clr_loader", "pythonnet", "faster_whisper", "ctranslate2", "onnxruntime",
            "fastembed", "tokenizers", "pyaudiowpatch", "uvicorn", "keyring", "pynput",
            "google.genai", "py_rust_stemmers", "pypdf"):
    try:
        d, b, h = collect_all(pkg)
        datas += d; binaries += b; hiddenimports += h
    except Exception as e:  # optional package not installed
        print(f"[spec] skip {pkg}: {e}")
for pkg in ("keyring", "fastembed", "faster_whisper", "huggingface_hub", "tokenizers",
            "anthropic", "openai", "google-genai", "pywebview"):
    try:
        datas += copy_metadata(pkg)
    except Exception as e:
        print(f"[spec] no metadata for {pkg}: {e}")

a = Analysis(
    [os.path.join(HERE, "launch.py")],
    pathex=[ROOT],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["tkinter", "matplotlib", "IPython", "pytest", "PyQt5", "PyQt6", "PySide2", "PySide6",
              "torch", "tensorflow", "pandas"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name=NAME,
    icon=os.path.join(ROOT, "app", "static", "icon.ico"),
    version=os.path.join(HERE, "version_info.txt"),
    console=False,          # no black console window
    upx=False,              # UPX slows startup and upsets antivirus
)
coll = COLLECT(exe, a.binaries, a.datas, name=NAME, upx=False)
