"""python -m engine  →  erp_mix CLI."""

from __future__ import annotations

import sys
from pathlib import Path

_ENGINE_DIR = Path(__file__).resolve().parent
if str(_ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(_ENGINE_DIR))

from erp_mix import main

if __name__ == "__main__":
    raise SystemExit(main())
