"""Gather the speech + memory models into packaging/models so the installed app works offline.

Uses copies already downloaded on this PC when possible, otherwise downloads them.
  models/whisper/base.en   accurate transcript (default speech model)
  models/whisper/tiny.en   fast question detection
  models/fastembed/...     memory search (BAAI/bge-small-en-v1.5)
"""
import os
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE / "models"
sys.path.insert(0, str(HERE.parent))


def whisper(name: str) -> None:
    dest = OUT / "whisper" / name
    if (dest / "model.bin").exists():
        print(f"whisper {name}: already collected")
        return
    from huggingface_hub import snapshot_download
    repo = f"Systran/faster-whisper-{name}"
    try:
        src = snapshot_download(repo, local_files_only=True)
    except Exception:
        print(f"whisper {name}: downloading...")
        src = snapshot_download(repo)
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(src, dest, ignore=shutil.ignore_patterns(".gitattributes", "README.md"))  # real files only
    print(f"whisper {name}: {sum(f.stat().st_size for f in dest.iterdir()) / 1e6:.0f} MB")


def fastembed() -> None:
    from app.memory import EMBED_MODEL
    dest = OUT / "fastembed"
    cache = Path(tempfile.gettempdir()) / "fastembed_cache"
    if not dest.exists() and cache.is_dir() and any(cache.glob("models--*bge-small*")):
        shutil.copytree(cache, dest, ignore=shutil.ignore_patterns(".locks", "tmp"))
    # Load from the collected folder (downloads into it if still missing) to prove it's complete.
    from fastembed import TextEmbedding
    TextEmbedding(EMBED_MODEL, cache_dir=str(dest))
    # Windows caches hold each file twice (blob + snapshot copy); the snapshot is all
    # fastembed needs offline, so drop the blob copies (~-130 MB in the installer).
    for blobs in [dest / "blobs", *dest.glob("models--*/blobs")]:
        shutil.rmtree(blobs, ignore_errors=True)
    size = sum(f.stat().st_size for f in dest.rglob("*") if f.is_file())
    print(f"fastembed {EMBED_MODEL}: {size / 1e6:.0f} MB")


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    whisper("base.en")
    whisper("tiny.en")
    fastembed()
    print("models ready in", OUT)
