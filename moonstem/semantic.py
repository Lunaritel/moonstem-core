"""Meaning search (optional): turn text into a list of 256 numbers where similar MEANINGS land close.

The model is potion-base-8M (Model2Vec, MIT licence): a "static embedding" model. It's not a
neural network you run: it's one table, 29,528 word-pieces × 256 numbers (30 MB). Encoding text is:

  1. normalize   lowercase, strip accents, clean control characters
  2. split       into words and punctuation
  3. WordPiece   break words into known pieces: "unhappiness" → un, ##happi, ##ness
  4. average     look up each piece's row in the table and average them, then scale to length 1

We read the table directly (memory-mapped: the OS loads only the rows we touch) instead of using
the official `model2vec` library: same numbers, but ~0.1 s to start instead of 4-6 s, and no
packages beyond numpy. tests/test_semantic.py checks our output matches the official library.

Enable with `python -m moonstem semantic enable` (downloads 31 MB once). Without it, Moonstem
simply uses word search alone.
"""
from __future__ import annotations

import hashlib
import json
import marshal
import statistics
import struct
import unicodedata
from functools import lru_cache
from pathlib import Path

import os

MODEL = "potion-base-8M"
REPO = "minishlab/potion-base-8M"
REVISION = "bf8b056651a2c21b8d2565580b8569da283cab23"     # pinned: the exact files we tested against
FILES = {   # name -> SHA-256 fingerprint; a damaged or tampered download is rejected
    "model.safetensors": "f65d0f325faadc1e121c319e2faa41170d3fa07d8c89abd48ca5358d9a223de2",
    "tokenizer.json": "e67e803f624fb4d67dea1c730d06e1067e1b14d830e2c2202569e3ef0f70bb50",
    "config.json": "2a6ac0e9aaa356a68a5688070db78fc3a464fefe85d2f06a1905ce3718687553",
}
DIM = 256
MAX_TOKENS = 512


def model_dir() -> Path:
    """One shared home for the model (it's a tool, not data): ~/.moonstem/models/<model>.
    Override with MOONSTEM_MODELS. Independent of which database is open."""
    base = os.environ.get("MOONSTEM_MODELS")
    return (Path(base) if base else Path.home() / ".moonstem" / "models") / MODEL


def numpy_available() -> bool:
    try:
        import numpy  # noqa: F401
        return True
    except ImportError:
        return False


def installed(folder: Path | None = None) -> bool:
    folder = folder or model_dir()
    return numpy_available() and all((folder / f).exists() for f in FILES)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def download(folder: Path | None = None, say=print) -> Path:
    """Fetch the pinned model files from Hugging Face and verify their fingerprints."""
    import urllib.request   # imported here, not at the top: it costs ~0.4 s and is only needed to download
    folder = folder or model_dir()
    folder.mkdir(parents=True, exist_ok=True)
    for name, digest in FILES.items():
        target = folder / name
        if target.exists() and (not digest or sha256(target) == digest):
            continue
        url = f"https://huggingface.co/{REPO}/resolve/{REVISION}/{name}"
        tmp = target.with_suffix(target.suffix + ".part")
        say(f"  downloading {name} ...")
        with urllib.request.urlopen(url, timeout=60) as r, open(tmp, "wb") as f:
            while chunk := r.read(1 << 20):
                f.write(chunk)
        if digest and sha256(tmp) != digest:
            tmp.unlink()
            raise RuntimeError(f"{name}: fingerprint mismatch (damaged download); nothing was installed")
        tmp.replace(target)
    return folder


# ---------------------------------------------------------------------------- text → word-pieces
def _is_control(ch: str) -> bool:
    if ch in "\t\n\r":
        return False
    return unicodedata.category(ch) in ("Cc", "Cf")


def _is_whitespace(ch: str) -> bool:
    return ch in " \t\n\r" or unicodedata.category(ch) == "Zs"


def _is_punctuation(ch: str) -> bool:
    cp = ord(ch)
    if 33 <= cp <= 47 or 58 <= cp <= 64 or 91 <= cp <= 96 or 123 <= cp <= 126:
        return True
    return unicodedata.category(ch).startswith("P")


def _is_cjk(cp: int) -> bool:
    return (0x4E00 <= cp <= 0x9FFF or 0x3400 <= cp <= 0x4DBF or 0x20000 <= cp <= 0x2A6DF or
            0x2A700 <= cp <= 0x2B73F or 0x2B740 <= cp <= 0x2B81F or 0x2B820 <= cp <= 0x2CEAF or
            0xF900 <= cp <= 0xFAFF or 0x2F800 <= cp <= 0x2FA1F)


def normalize(text: str) -> str:
    """BERT-style normalization: clean, space out CJK characters, strip accents, lowercase."""
    out = []
    for ch in text:
        cp = ord(ch)
        if cp == 0 or cp == 0xFFFD or _is_control(ch):
            continue
        if _is_whitespace(ch):
            out.append(" ")
        elif _is_cjk(cp):
            out.append(f" {ch} ")
        else:
            out.append(ch)
    text = unicodedata.normalize("NFD", "".join(out))
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Mn")   # é → e
    return text.lower()


def pre_tokenize(text: str) -> list[str]:
    """Split on whitespace, and make every punctuation character its own token."""
    words = []
    for chunk in text.split():
        cur = ""
        for ch in chunk:
            if _is_punctuation(ch):
                if cur:
                    words.append(cur)
                    cur = ""
                words.append(ch)
            else:
                cur += ch
        if cur:
            words.append(cur)
    return words


# ---------------------------------------------------------------------------- the model
class _Model:
    """Shared part: the word list (vocabulary) and the location of the number table in the file."""

    def __init__(self, folder: Path | None = None):
        folder = folder or model_dir()
        self.vocab, self.unk, self.max_chars_per_word, self.median_token_length = _load_vocab(folder)
        self.path = folder / "model.safetensors"
        with open(self.path, "rb") as f:                  # safetensors: 8-byte header size, JSON header, raw numbers
            n = struct.unpack("<Q", f.read(8))[0]
            info = json.loads(f.read(n))["embeddings"]
        self.dtype = info["dtype"]
        self.shape = tuple(info["shape"])
        self.offset = 8 + n + info["data_offsets"][0]
        self._pieces = lru_cache(maxsize=50_000)(self._wordpiece)

    def _wordpiece(self, word: str) -> tuple[int, ...]:
        """Greedy longest-match-first. If any part has no match, the whole word is unknown (dropped)."""
        if len(word) > self.max_chars_per_word:
            return ()
        ids, start = [], 0
        while start < len(word):
            end, found = len(word), None
            while start < end:
                piece = word[start:end] if start == 0 else "##" + word[start:end]
                if piece in self.vocab:
                    found = self.vocab[piece]
                    break
                end -= 1
            if found is None:
                return ()
            ids.append(found)
            start = end
        return tuple(ids)

    def tokenize(self, text: str) -> list[int]:
        text = text[: MAX_TOKENS * self.median_token_length]
        ids = [i for w in pre_tokenize(normalize(text)) for i in self._pieces(w) if i != self.unk]
        return ids[:MAX_TOKENS]


class Embedder(_Model):
    """Full version (numpy): fast for comparing a question with thousands of notes at once.
    Used by the long-running memory server, where loading numpy once doesn't matter."""

    def __init__(self, folder: Path | None = None):
        super().__init__(folder)
        import numpy as np
        self.np = np
        dtype = {"F32": np.float32, "F16": np.float16}[self.dtype]
        # memory-map: the table stays on disk and the OS pages in only the rows we read
        self.table = np.memmap(self.path, dtype=dtype, mode="r", offset=self.offset, shape=self.shape)

    def encode(self, text: str):
        """Text → 256 numbers, scaled to length 1 (so a dot product = cosine similarity)."""
        np = self.np
        ids = self.tokenize(text)
        if not ids:
            return np.zeros(DIM, dtype=np.float32)
        v = self.table[ids].astype(np.float32).mean(axis=0)
        return v / (np.linalg.norm(v) + 1e-32)


class LiteEmbedder(_Model):
    """No-numpy version for the per-message hook: importing numpy costs ~1 s per launch on some
    machines, so this reads just the ~10 rows a question needs straight from the file."""

    def __init__(self, folder: Path | None = None):
        super().__init__(folder)
        self.fmt = "<%d%s" % (self.shape[1], "f" if self.dtype == "F32" else "e")
        self.row_bytes = self.shape[1] * (4 if self.dtype == "F32" else 2)

    def encode(self, text: str) -> list[float]:
        ids = self.tokenize(text)
        if not ids:
            return [0.0] * DIM
        total = [0.0] * DIM
        with open(self.path, "rb") as f:
            for i in ids:
                f.seek(self.offset + i * self.row_bytes)
                for d, x in enumerate(struct.unpack(self.fmt, f.read(self.row_bytes))):
                    total[d] += x
        norm = sum(x * x for x in total) ** 0.5 or 1.0
        return [x / norm for x in total]


def _load_vocab(folder: Path):
    """Word list from tokenizer.json, cached in a fast binary format (marshal) after the first load:
    parsing the 0.7 MB JSON on every hook launch was a noticeable share of startup time."""
    src, cache = folder / "tokenizer.json", folder / "vocab.marshal"
    stamp = (src.stat().st_size, int(src.stat().st_mtime))
    try:
        data = marshal.loads(cache.read_bytes())
        if tuple(data[0]) == stamp:
            return data[1], data[2], data[3], data[4]
    except (OSError, ValueError, EOFError, TypeError, IndexError):
        pass
    tok = json.loads(src.read_text(encoding="utf-8"))["model"]
    vocab = tok["vocab"]
    out = (vocab, vocab.get(tok.get("unk_token", "[UNK]")), tok.get("max_input_chars_per_word", 100),
           int(statistics.median(len(t) for t in vocab)))
    try:
        cache.write_bytes(marshal.dumps((list(stamp), *out)))
    except OSError:
        pass
    return out


def files_present(folder: Path | None = None) -> bool:
    folder = folder or model_dir()
    return all((folder / f).exists() for f in FILES)


_cached: Embedder | None = None
_cached_lite: LiteEmbedder | None = None


def get_embedder() -> Embedder | None:
    """The shared full embedder, or None if meaning search isn't enabled (no model or no numpy)."""
    global _cached
    if _cached is None and installed():
        _cached = Embedder()
    elif _cached is not None and not installed():
        _cached = None                   # turned off (semantic disable) while this program was running
    return _cached


def get_lite_embedder() -> LiteEmbedder | None:
    """The no-numpy embedder (for the hook), or None if the model isn't installed."""
    global _cached_lite
    if _cached_lite is None and files_present():
        _cached_lite = LiteEmbedder()
    return _cached_lite
