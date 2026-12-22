"""Compatibility ASGI entry point for the supported local development API.

Use ``uvicorn dev_server:app`` from ``backend/``. The earlier production
prototype is retained as ``main_prototype.py`` and is not a runnable service.
"""

import sys
from pathlib import Path

BACKEND_ROOT = str(Path(__file__).resolve().parent)
if BACKEND_ROOT not in sys.path:
    sys.path.insert(0, BACKEND_ROOT)

from dev_server import app  # noqa: E402

__all__ = ["app"]
