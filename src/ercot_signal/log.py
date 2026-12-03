"""Structured (JSON lines) logging."""

from __future__ import annotations

import datetime as dt
import json
import logging
import sys
from typing import Any


class JsonFormatter(logging.Formatter):
    """Format records as one JSON object per line."""

    def format(self, record: logging.LogRecord) -> str:
        """Render one record."""
        row: dict[str, Any] = {
            "ts": dt.datetime.fromtimestamp(record.created, dt.UTC).isoformat(),
            "level": record.levelname,
            "event": record.getMessage(),
        }
        row.update(getattr(record, "ctx", {}))
        if record.exc_info:
            row["exc"] = self.formatException(record.exc_info)
        return json.dumps(row, default=str)


def setup() -> None:
    """Install the JSON handler on the root logger."""
    h = logging.StreamHandler(sys.stderr)
    h.setFormatter(JsonFormatter())
    logging.basicConfig(level=logging.INFO, handlers=[h], force=True)
    logging.getLogger("httpx").setLevel(logging.WARNING)


def info(event: str, **ctx: Any) -> None:
    """Log an event with fields."""
    logging.getLogger("ercot_signal").info(event, extra={"ctx": ctx})


def error(event: str, **ctx: Any) -> None:
    """Log an error event with fields."""
    logging.getLogger("ercot_signal").error(event, extra={"ctx": ctx})
