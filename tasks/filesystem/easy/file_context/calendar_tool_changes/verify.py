#!/usr/bin/env python3
"""Check the per-tool change report for the six fixed calendar snapshots."""

import json
import os
from pathlib import Path


MODES = "inputSchema.properties.mode.enum"
REQUIRED = "inputSchema.required"
EXPECTED = {
    "A": {"list_events": ["description"], "update_event": []},
    "B": {"list_events": [], "update_event": [MODES]},
    "C": {"list_events": [REQUIRED], "update_event": []},
    "D": {"list_events": [REQUIRED], "update_event": [MODES]},
    "E": {"list_events": [], "update_event": []},
    "F": {"list_events": [], "update_event": [MODES]},
}


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def verify():
    directory = os.environ.get("FILESYSTEM_TEST_DIR")
    if not directory:
        return False

    report = Path(directory) / "calendar_changes.json"
    try:
        if report.is_symlink() or not report.is_file():
            return False
        with report.open(encoding="utf-8") as stream:
            actual = json.load(stream, object_pairs_hook=unique_keys)
    except (OSError, ValueError, RecursionError):
        return False
    return actual == EXPECTED


if __name__ == "__main__":
    passed = verify()
    print("Task verification: PASS" if passed else "Task verification: FAIL")
    raise SystemExit(0 if passed else 1)
