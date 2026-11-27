"""`python -m moonstem semantic enable | status | disable`: turn meaning search on or off."""
from __future__ import annotations

import shutil
import sys
import time

from . import semantic


def main(argv: list[str]) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    action = argv[0] if argv else "status"
    from .vault import Vault

    if action == "enable":
        if not semantic.numpy_available():
            print("✗ meaning search needs numpy: pip install numpy")
            return 1
        print(f"Model: {semantic.REPO} (31 MB, MIT licence) → {semantic.model_dir()}")
        semantic.download()
        print("✓ model files downloaded and fingerprint-verified")
        with Vault() as v:
            t = time.time()
            with v.db:
                n = v.refresh_embeddings()
            print(f"✓ meaning-vectors computed for {n} note(s) in {time.time() - t:.1f}s")
        print("Meaning search is on. Restart Claude Code (or /mcp → reconnect) so the memory tools use it.")
        return 0

    if action == "status":
        print(f"model folder: {semantic.model_dir()}")
        print(f"numpy available: {semantic.numpy_available()} | model installed: {semantic.installed()}")
        with Vault() as v:
            nodes = v.db.execute("SELECT COUNT(*) FROM nodes").fetchone()[0]
            vecs = v.db.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0]
        print(f"notes with meaning-vectors: {vecs}/{nodes}")
        return 0

    if action == "disable":
        with Vault() as v, v.db:
            v.db.execute("DELETE FROM embeddings")
        if semantic.model_dir().exists():
            shutil.rmtree(semantic.model_dir())
        print("✓ meaning search off (model and vectors removed). Word search keeps working as before.")
        return 0

    print("usage: python -m moonstem semantic [enable|status|disable]")
    return 2
