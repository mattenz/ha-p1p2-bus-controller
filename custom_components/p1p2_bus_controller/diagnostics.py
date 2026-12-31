"""Diagnostics: bridge status, recent main-mode messages, learning readiness and analysis (no credentials)."""
from __future__ import annotations

from typing import Any


async def async_get_config_entry_diagnostics(hass, entry) -> dict[str, Any]:
    rt = entry.runtime_data
    lr = rt.learning
    return {
        "topics": {"status": rt.bridge.topics.status, "command": rt.bridge.topics.command},
        "main_firmware": rt.bridge.main_firmware,
        "status": rt.bridge.status,
        "recent_messages": rt.bridge.last_messages,
        "profile_status": rt.bridge.profile_status,
        "learning": {
            "state": lr.state,
            "started": lr.started,
            "readiness": lr.readiness(),
            "report": lr.report,
            "profile": lr.profile_text,
            "profile_hex": lr.profile_blob.hex() if lr.profile_blob else None,
            "error": lr.error,
        },
        "find_sensors": {
            "running": rt.finding.running,
            "hours": rt.finding.hours,
            "result": None if (r := rt.finding.result) is None else {**r, "found": [s.as_dict() for s in r["found"]]},
            "accepted": list(rt.found.specs.values()),
        },
    }
