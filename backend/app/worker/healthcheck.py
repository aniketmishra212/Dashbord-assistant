"""Worker liveness health check verifying fresh heartbeat file written by runner.py (SRE-01)."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from app.core.config import get_settings


def main() -> int:
    settings = get_settings()
    hb_path = Path(settings.temp_dir) / f"worker_heartbeat_{settings.worker_id}.json"
    if not hb_path.exists():
        print(f"Heartbeat file missing: {hb_path}", file=sys.stderr)
        return 1
    try:
        data = json.loads(hb_path.read_text(encoding="utf-8"))
        age = time.time() - float(data["timestamp"])
        max_age = settings.worker_heartbeat_max_age_seconds
        if age > max_age:
            print(f"Heartbeat stale ({age:.1f}s > {max_age}s)", file=sys.stderr)
            return 1
        return 0
    except Exception as exc:
        print(f"Heartbeat check failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
