"""Keep API tests isolated from the real simulator state file."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

_STATE_FILE = Path(tempfile.gettempdir()) / "smart-home-simulator-tests" / "state.json"
_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
_STATE_FILE.unlink(missing_ok=True)
os.environ["SIMULATOR_STATE_FILE"] = str(_STATE_FILE)
