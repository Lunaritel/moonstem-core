"""Test safety: point every default location at a throwaway folder, before anything else is imported.

Without this a test (or a daemon a test starts, which inherits os.environ) could touch the real
~/.moonstem: prune real backups, sync the real repo, or self-update the real checkout.
"""
import atexit
import os
import shutil
import tempfile

_SAFE = tempfile.mkdtemp(prefix="moonstem-tests-")
atexit.register(shutil.rmtree, _SAFE, ignore_errors=True)
os.environ["MOONSTEM_DB"] = os.path.join(_SAFE, "default", "moonstem.db")
os.environ["MOONSTEM_BACKUP_DIR"] = os.path.join(_SAFE, "backups")
os.environ["MOONSTEM_SYNC_DIR"] = os.path.join(_SAFE, "sync")
os.environ["MOONSTEM_NO_AUTO_UPDATE"] = "1"
# Subprocesses (`python -m moonstem ...`, daemons) must run THIS checkout, not whichever copy is
# installed: otherwise a branch with a newer schema is tested against the live code.
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.environ["PYTHONPATH"] = os.pathsep.join(p for p in (_ROOT, os.environ.get("PYTHONPATH")) if p)
