"""Compatibility import for ``uvicorn app.main:app`` from ``backend/``.

This exposes the supported local development API; it does not claim to be the
production deployment described in the blueprint.
"""

import sys
from pathlib import Path

BACKEND_ROOT = str(Path(__file__).resolve().parents[1])
if BACKEND_ROOT not in sys.path:
    sys.path.insert(0, BACKEND_ROOT)

from dev_server import app  # noqa: E402

__all__ = ["app"]
