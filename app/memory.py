"""Long-term memory: past meetings, summaries, notes and documents.

Everything is stored locally in data/memory.db. Text is split into chunks and
embedded with a small local model (fastembed / bge-small) so the assistant can
pull relevant history into each answer.
"""
from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path

import numpy as np

from .config import DATA_DIR

DB_PATH = DATA_DIR / "memory.db"
EMBED_MODEL = "BAAI/bge-small-en-v1.5"

SCHEMA = """
CREATE TABLE IF NOT EXISTS meetings(
  id INTEGER PRIMARY KEY, title TEXT, started_at REAL, ended_at REAL,
  summary TEXT, account_label TEXT);
CREATE TABLE IF NOT EXISTS utterances(
  id INTEGER PRIMARY KEY, meeting_id INTEGER, t REAL, speaker TEXT, text TEXT);
CREATE TABLE IF NOT EXISTS qa(
  id INTEGER PRIMARY KEY, meeting_id INTEGER, t REAL, question TEXT, answer TEXT);
CREATE TABLE IF NOT EXISTS docs(
  id INTEGER PRIMARY KEY, name TEXT, kind TEXT, added_at REAL, content TEXT);
CREATE TABLE IF NOT EXISTS chunks(
  id INTEGER PRIMARY KEY, meeting_id INTEGER, doc_id INTEGER, kind TEXT,
  label TEXT, text TEXT, created_at REAL, embedding BLOB);
CREATE INDEX IF NOT EXISTS ix_utt_meeting ON utterances(meeting_id);
CREATE INDEX IF NOT EXISTS ix_chunks_meeting ON chunks(meeting_id);
"""


def chunk_text(text: str, size: int = 1200, overlap: int = 200) -> list[str]:
    text = text.strip()
    if len(text) <= size:
        return [text] if text else []
    out, i = [], 0
    while i < len(text):
        end = min(len(text), i + size)
        # try to break on a newline or sentence end
        cut = max(text.rfind("\n", i + size // 2, end), text.rfind(". ", i + size // 2, end))
        if cut > i and end < len(text):
            end = cut + 1
        out.append(text[i:end].strip())
        if end >= len(text):
            break
        i = max(end - overlap, i + 1)
    return [c for c in out if c]


class Memory:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.db = sqlite3.connect(DB_PATH, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        cols = {r["name"] for r in self.db.execute("PRAGMA table_info(meetings)")}
        if "mode" not in cols:  # added with Interview/Casual modes; older meetings count as casual
            self.db.execute("ALTER TABLE meetings ADD COLUMN mode TEXT DEFAULT 'casual'")
        self.db.commit()
        self._embedder = None
        self._matrix: np.ndarray | None = None
        self._ids: list[int] = []
        self._dirty = True

    # ---------- embeddings ----------
    def _embed(self, texts: list[str], query: bool = False) -> np.ndarray:
        if self._embedder is None:
            from fastembed import TextEmbedding

            from .config import MODELS_DIR
            bundled = MODELS_DIR / "fastembed"  # packaged with the installed app (works offline)
            self._embedder = TextEmbedding(EMBED_MODEL, cache_dir=str(bundled) if bundled.is_dir() else None)
        if query:
            vecs = list(self._embedder.query_embed(texts))
        else:
            vecs = list(self._embedder.embed(texts))
        m = np.array(vecs, dtype=np.float32)
        m /= np.linalg.norm(m, axis=1, keepdims=True) + 1e-9
        return m

    def warmup(self) -> None:
        try:
            self._embed(["warmup"], query=True)
        except Exception:
            pass

    def _add_chunks(self, items: list[tuple]) -> None:
        """items: (meeting_id, doc_id, kind, label, text)"""
        items = [it for it in items if it[4].strip()]
        if not items:
            return
        vecs = self._embed([it[4] for it in items])
        with self.lock:
            now = time.time()
            self.db.executemany(
                "INSERT INTO chunks(meeting_id, doc_id, kind, label, text, created_at, embedding) VALUES(?,?,?,?,?,?,?)",
                [(*it, now, vecs[i].tobytes()) for i, it in enumerate(items)],
            )
            self.db.commit()
            self._dirty = True

    def _load_matrix(self) -> None:
        with self.lock:
            rows = self.db.execute("SELECT id, embedding FROM chunks").fetchall()
        self._ids = [r["id"] for r in rows]
        self._matrix = (np.vstack([np.frombuffer(r["embedding"], dtype=np.float32) for r in rows])
                        if rows else None)
        self._dirty = False

    def search(self, query: str, k: int = 6, exclude_meeting: int | None = None) -> list[dict]:
        if not query.strip():
            return []
        if self._dirty:
            self._load_matrix()
        if self._matrix is None:
            return []
        q = self._embed([query], query=True)[0]
        scores = self._matrix @ q
        order = np.argsort(-scores)
        out = []
        with self.lock:
            for idx in order[: k * 3]:
                if scores[idx] < 0.45:
                    break
                row = self.db.execute("SELECT * FROM chunks WHERE id=?", (self._ids[idx],)).fetchone()
                if row is None or (exclude_meeting and row["meeting_id"] == exclude_meeting):
                    continue
                out.append({"kind": row["kind"], "label": row["label"], "text": row["text"],
                            "score": float(scores[idx])})
                if len(out) >= k:
                    break
        return out

    # ---------- meetings ----------
    def start_meeting(self, title: str, account_label: str, mode: str = "casual") -> int:
        with self.lock:
            cur = self.db.execute("INSERT INTO meetings(title, started_at, account_label, mode) VALUES(?,?,?,?)",
                                  (title, time.time(), account_label, mode))
            self.db.commit()
            return cur.lastrowid

    def meeting_mode(self, meeting_id: int) -> str | None:
        with self.lock:
            r = self.db.execute("SELECT mode FROM meetings WHERE id=?", (meeting_id,)).fetchone()
        return r["mode"] if r else None

    def set_meeting_mode(self, meeting_id: int, mode: str) -> None:
        with self.lock:
            self.db.execute("UPDATE meetings SET mode=? WHERE id=?", (mode, meeting_id))
            self.db.commit()

    def add_utterance(self, meeting_id: int, t: float, speaker: str, text: str) -> None:
        with self.lock:
            self.db.execute("INSERT INTO utterances(meeting_id, t, speaker, text) VALUES(?,?,?,?)",
                            (meeting_id, t, speaker, text))
            self.db.commit()

    def add_qa(self, meeting_id: int | None, question: str, answer: str) -> None:
        with self.lock:
            self.db.execute("INSERT INTO qa(meeting_id, t, question, answer) VALUES(?,?,?,?)",
                            (meeting_id, time.time(), question, answer))
            self.db.commit()

    def transcript(self, meeting_id: int) -> list[dict]:
        with self.lock:
            rows = self.db.execute("SELECT id, t, speaker, text FROM utterances WHERE meeting_id=? ORDER BY t",
                                   (meeting_id,)).fetchall()
        return [dict(r) for r in rows]

    def end_meeting(self, meeting_id: int, title: str, summary: str) -> None:
        with self.lock:
            self.db.execute("UPDATE meetings SET ended_at=?, title=?, summary=? WHERE id=?",
                            (time.time(), title, summary, meeting_id))
            self.db.commit()

    def index_meeting(self, meeting_id: int) -> None:
        with self.lock:
            m = self.db.execute("SELECT * FROM meetings WHERE id=?", (meeting_id,)).fetchone()
            self.db.execute("DELETE FROM chunks WHERE meeting_id=?", (meeting_id,))
            self.db.commit()
        if m is None:
            return
        date = time.strftime("%Y-%m-%d", time.localtime(m["started_at"]))
        label = f"{m['title']} ({date})"
        lines = [f"{'Me' if u['speaker'] == 'me' else 'Them'}: {u['text']}" for u in self.transcript(meeting_id)]
        items = [(meeting_id, None, "summary", label, c) for c in chunk_text(m["summary"] or "", 1500, 100)]
        items += [(meeting_id, None, "transcript", label, c) for c in chunk_text("\n".join(lines))]
        self._add_chunks(items)

    def list_meetings(self) -> list[dict]:
        with self.lock:
            rows = self.db.execute(
                "SELECT m.id, m.title, m.started_at, m.ended_at, m.summary, m.account_label, m.mode, "
                "(SELECT COUNT(*) FROM utterances u WHERE u.meeting_id=m.id) AS n "
                "FROM meetings m ORDER BY m.started_at DESC").fetchall()
        return [dict(r) for r in rows]

    def get_meeting(self, meeting_id: int) -> dict | None:
        with self.lock:
            m = self.db.execute("SELECT * FROM meetings WHERE id=?", (meeting_id,)).fetchone()
            qa = self.db.execute("SELECT id, question, answer, t FROM qa WHERE meeting_id=? ORDER BY t",
                                 (meeting_id,)).fetchall()
        if m is None:
            return None
        return {**dict(m), "transcript": self.transcript(meeting_id), "qa": [dict(r) for r in qa]}

    def delete_meeting(self, meeting_id: int) -> None:
        with self.lock:
            for tbl, col in (("utterances", "meeting_id"), ("qa", "meeting_id"),
                             ("chunks", "meeting_id"), ("meetings", "id")):
                self.db.execute(f"DELETE FROM {tbl} WHERE {col}=?", (meeting_id,))
            self.db.commit()
            self._dirty = True

    # ---------- editing past meetings ----------
    def update_meeting(self, meeting_id: int, title: str | None = None, summary: str | None = None) -> bool:
        with self.lock:
            if self.db.execute("SELECT 1 FROM meetings WHERE id=?", (meeting_id,)).fetchone() is None:
                return False
            if title is not None:
                self.db.execute("UPDATE meetings SET title=? WHERE id=?", (title, meeting_id))
            if summary is not None:
                self.db.execute("UPDATE meetings SET summary=? WHERE id=?", (summary, meeting_id))
            self.db.commit()
        return True

    def _row_meeting(self, table: str, row_id: int) -> int | None:
        r = self.db.execute(f"SELECT meeting_id FROM {table} WHERE id=?", (row_id,)).fetchone()
        return r["meeting_id"] if r else None

    def update_utterance(self, utt_id: int, text: str) -> int | None:
        """Returns the meeting id, or None if the line doesn't exist."""
        with self.lock:
            mid = self._row_meeting("utterances", utt_id)
            if mid is not None:
                self.db.execute("UPDATE utterances SET text=? WHERE id=?", (text, utt_id))
                self.db.commit()
        return mid

    def delete_utterance(self, utt_id: int) -> int | None:
        with self.lock:
            mid = self._row_meeting("utterances", utt_id)
            if mid is not None:
                self.db.execute("DELETE FROM utterances WHERE id=?", (utt_id,))
                self.db.commit()
        return mid

    def update_qa(self, qa_id: int, question: str | None = None, answer: str | None = None) -> int | None:
        with self.lock:
            mid = self._row_meeting("qa", qa_id)
            if mid is not None:
                if question is not None:
                    self.db.execute("UPDATE qa SET question=? WHERE id=?", (question, qa_id))
                if answer is not None:
                    self.db.execute("UPDATE qa SET answer=? WHERE id=?", (answer, qa_id))
                self.db.commit()
        return mid

    def delete_qa(self, qa_id: int) -> int | None:
        with self.lock:
            mid = self._row_meeting("qa", qa_id)
            if mid is not None:
                self.db.execute("DELETE FROM qa WHERE id=?", (qa_id,))
                self.db.commit()
        return mid

    def reset_all(self) -> None:
        """Forget everything: meetings, transcripts, Q&A, notes and documents."""
        with self.lock:
            for tbl in ("utterances", "qa", "chunks", "meetings", "docs"):
                self.db.execute(f"DELETE FROM {tbl}")
            self.db.commit()
            self.db.execute("VACUUM")  # actually wipe the old text from the file
            self._matrix, self._ids, self._dirty = None, [], True

    # ---------- documents & notes ----------
    def add_document(self, name: str, kind: str, content: str) -> int:
        with self.lock:
            cur = self.db.execute("INSERT INTO docs(name, kind, added_at, content) VALUES(?,?,?,?)",
                                  (name, kind, time.time(), content))
            self.db.commit()
            doc_id = cur.lastrowid
        self._add_chunks([(None, doc_id, kind, name, c) for c in chunk_text(content)])
        return doc_id

    def list_docs(self) -> list[dict]:
        with self.lock:
            rows = self.db.execute("SELECT id, name, kind, added_at, length(content) AS size "
                                   "FROM docs ORDER BY added_at DESC").fetchall()
        return [dict(r) for r in rows]

    def delete_doc(self, doc_id: int) -> None:
        with self.lock:
            self.db.execute("DELETE FROM chunks WHERE doc_id=?", (doc_id,))
            self.db.execute("DELETE FROM docs WHERE id=?", (doc_id,))
            self.db.commit()
            self._dirty = True


def extract_text(filename: str, data: bytes) -> str:
    ext = Path(filename).suffix.lower()
    if ext == ".pdf":
        import io
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(data))
        return "\n\n".join((p.extract_text() or "") for p in reader.pages)
    for enc in ("utf-8", "utf-16", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return ""


memory = Memory()
