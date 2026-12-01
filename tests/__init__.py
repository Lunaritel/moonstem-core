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
