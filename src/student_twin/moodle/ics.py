"""Read a Moodle calendar export (.ics) into deadline items.

The fallback for colleges where web services are off or sign-in is via
Google/Microsoft: every Moodle lets a student export their calendar as a
URL. It carries deadlines only - no submissions, grades or activity - so a
calendar-only connection powers the deadline radar and the planner, and the
live twin says it has nothing to model.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from .fetch import item


def _unfold(text: str) -> list[str]:
    lines: list[str] = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if raw.startswith((" ", "\t")) and lines:
            lines[-1] += raw[1:]
        else:
            lines.append(raw)
    return lines


def _unescape(v: str) -> str:
    return (v.replace("\\n", " ").replace("\\N", " ").replace("\\,", ",")
             .replace("\\;", ";").replace("\\\\", "\\")).strip()


def _when(params: str, value: str) -> int | None:
    v = value.strip()
    try:
        if "VALUE=DATE" in params.upper() or re.fullmatch(r"\d{8}", v):
            d = datetime.strptime(v[:8], "%Y%m%d")
            return int(d.replace(hour=23, minute=59).timestamp())
        if v.endswith("Z"):
            return int(datetime.strptime(v, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC).timestamp())
        return int(datetime.strptime(v[:15], "%Y%m%dT%H%M%S").timestamp())
    except ValueError:
        return None


_SUFFIX = re.compile(r"\s+(is due|closes|due|deadline)\s*$", re.I)


def parse_ics(text: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    ev: dict[str, Any] | None = None
    for line in _unfold(text):
        if line == "BEGIN:VEVENT":
            ev = {}
            continue
        if line == "END:VEVENT":
            if ev and ev.get("summary") and ev.get("due"):
                name = _SUFFIX.sub("", ev["summary"])
                kind = "quiz" if re.search(r"\bquiz\b", ev["summary"], re.I) or \
                    "closes" in ev["summary"].lower() else "event"
                items.append(item(key=f"ics:{ev.get('uid') or name + str(ev['due'])}",
                                  kind=kind, course=ev.get("course"), name=name,
                                  url=ev.get("url"), due_at=ev["due"]))
            ev = None
            continue
        if ev is None or ":" not in line:
            continue
        head, value = line.split(":", 1)
        name, _, params = head.partition(";")
        name = name.upper()
        if name == "SUMMARY":
            ev["summary"] = _unescape(value)
        elif name == "UID":
            ev["uid"] = value.strip()
        elif name == "CATEGORIES":
            ev["course"] = _unescape(value).split(",")[0] or None
        elif name == "URL":
            ev["url"] = value.strip()
        elif name in ("DTEND", "DTSTART"):
            t = _when(params, value)
            # Moodle puts the deadline in DTSTART; prefer it over DTEND.
            if t is not None and (name == "DTSTART" or "due" not in ev):
                ev["due"] = t
    return items
