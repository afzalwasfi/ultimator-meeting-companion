"""Check the collected models load with no internet access (as on a fresh PC)."""
import os
import sys
import time
from pathlib import Path

os.environ["HF_HUB_OFFLINE"] = "1"
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from app.memory import EMBED_MODEL  # noqa: E402

t = time.time()
from fastembed import TextEmbedding  # noqa: E402
v = list(TextEmbedding(EMBED_MODEL, cache_dir=str(HERE / "models" / "fastembed")).embed(["hello"]))[0]
print(f"fastembed ok: dim {len(v)} ({time.time() - t:.1f}s)")
from faster_whisper import WhisperModel  # noqa: E402
for n in ("base.en", "tiny.en"):
    t = time.time()
    WhisperModel(str(HERE / "models" / "whisper" / n), device="cpu", compute_type="int8")
    print(f"whisper {n} ok ({time.time() - t:.1f}s)")
