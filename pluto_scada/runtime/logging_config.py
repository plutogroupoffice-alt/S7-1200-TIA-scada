"""Rotating, plant-local file logging for the on-premise server.

Control-room PCs have no log collector: without this, every background exception (PLC
poll, backup, ledger posting) vanished into `except: pass`. Now each one lands in
`pluto_scada/logs/pluto_scada.log` with a 5 MB rotation and five kept files.
"""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler

from pluto_scada.config import LOG_DIR

LOG_FILE = LOG_DIR / "pluto_scada.log"
_FORMAT = "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"
_configured = False


def setup_logging(level: int = logging.INFO) -> logging.Logger:
    """Idempotent: safe to call from the app, the health checker or a script."""
    global _configured
    root = logging.getLogger("pluto")
    if _configured:
        return root

    root.setLevel(level)
    root.propagate = False

    formatter = logging.Formatter(_FORMAT)

    file_handler = RotatingFileHandler(LOG_FILE, maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8")
    file_handler.setFormatter(formatter)
    root.addHandler(file_handler)

    console = logging.StreamHandler()
    console.setFormatter(formatter)
    console.setLevel(logging.WARNING)
    root.addHandler(console)

    _configured = True
    return root


def get_logger(name: str, *args: object, **kwargs: object) -> logging.Logger:
    """Named logger for the application.

    ``*args/**kwargs`` are tolerated on purpose: some third-party stacks resolve a bare
    ``get_logger(...)`` to whichever implementation is importable first. Accepting extra
    arguments keeps that accidental resolution harmless instead of crashing the frozen
    desktop build at startup (seen in the CI smoke test as a 500 on /api/health).
    """
    setup_logging()
    return logging.getLogger(f"pluto.{name}")
