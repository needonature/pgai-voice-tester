"""Append-only structured event log, one file per call.

Everything the bridge, the Realtime client and the Director do is written here
with a millisecond offset from call start. It is the single source of truth for
debugging a call after the fact, and the offline detectors read it directly.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any


class EventLog:
    def __init__(self, path: Path, started_at: float | None = None) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.started_at = started_at or time.time()
        self._lock = threading.Lock()
        self._fh = self.path.open("a", encoding="utf-8")

    def offset(self) -> float:
        """Seconds since the call started."""
        return time.time() - self.started_at

    def emit(self, kind: str, **fields: Any) -> dict[str, Any]:
        record = {"t": round(self.offset(), 3), "kind": kind, **fields}
        line = json.dumps(record, ensure_ascii=False)
        with self._lock:
            self._fh.write(line + "\n")
            self._fh.flush()
        return record

    def close(self) -> None:
        with self._lock:
            if not self._fh.closed:
                self._fh.close()

    @staticmethod
    def read(path: Path) -> list[dict[str, Any]]:
        if not path.exists():
            return []
        out = []
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                out.append(json.loads(line))
        return out


def fmt_ts(seconds: float) -> str:
    """Format an offset as M:SS.s -- the citation format used in the bug report."""
    minutes, rem = divmod(max(0.0, seconds), 60)
    return f"{int(minutes)}:{rem:04.1f}"
