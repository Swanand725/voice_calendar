"""Sync read-only .ics calendar feeds (Canvas, Outlook) into data/calendar.json.

    python -m app.sync          # fetch configured feeds and print what changed

Configure feed URLs in data/config.json:
    {
      "canvas_ics_url": "https://.../calendar.ics",
      "outlook_ics_url": "https://.../calendar.ics",
      "sync_interval_min": 30
    }

Synced items are matched by external_id ("<source>:<uid>"). Manually added items
(source == "yours") are never modified or removed by sync, and completed status on
synced items is preserved across refreshes.
"""
import logging
import re
import urllib.error
import urllib.request
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from . import config, storage
from .models import Item, now_iso

log = logging.getLogger("atlas.sync")
FETCH_TIMEOUT = 20


# --------------------------------------------------------------- .ics parsing ---

def _unfold(text: str) -> list[str]:
    """RFC 5545 line unfolding: lines starting with space/tab continue the previous line."""
    lines = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if raw.startswith((" ", "\t")) and lines:
            lines[-1] += raw[1:]
        else:
            lines.append(raw)
    return lines


def _unescape(value: str) -> str:
    return (value.replace("\\n", "\n").replace("\\N", "\n")
                 .replace("\\,", ",").replace("\\;", ";").replace("\\\\", "\\").strip())


def _parse_dt(params: str, value: str) -> tuple[str, str | None] | None:
    """Return (YYYY-MM-DD, HH:MM or None) in local time, or None if unparseable."""
    value = value.strip()
    if "VALUE=DATE" in params.upper() or re.fullmatch(r"\d{8}", value):
        try:
            d = datetime.strptime(value[:8], "%Y%m%d").date()
            return d.isoformat(), None
        except ValueError:
            return None

    m = re.fullmatch(r"(\d{8})T(\d{6})(Z?)", value)
    if not m:
        return None
    try:
        dt = datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S")
    except ValueError:
        return None

    if m.group(3) == "Z":
        dt = dt.replace(tzinfo=timezone.utc).astimezone()
    else:
        tz_match = re.search(r"TZID=([^;:]+)", params, re.IGNORECASE)
        if tz_match:
            tz_name = tz_match.group(1).strip('"')
            try:
                dt = dt.replace(tzinfo=ZoneInfo(tz_name)).astimezone()
            except Exception:
                pass                       # keep floating local time if tz name isn't known
    return dt.strftime("%Y-%m-%d"), dt.strftime("%H:%M")


def parse_ics(text: str, source: str) -> list[dict]:
    """Parse VEVENT entries from .ics text into normalized dicts ready for upsert."""
    events = []
    current = None
    for line in _unfold(text):
        upper = line.upper()
        if upper == "BEGIN:VEVENT":
            current = {}
            continue
        if upper == "END:VEVENT":
            if current and current.get("title") and current.get("date") and current.get("uid"):
                events.append({
                    "external_id": f"{source}:{current['uid']}",
                    "source": source,
                    "title": current["title"],
                    "date": current["date"],
                    "time": current.get("time"),
                    "location": current.get("location", ""),
                    "notes": current.get("notes", ""),
                })
            current = None
            continue
        if current is None or ":" not in line:
            continue

        head, value = line.split(":", 1)
        if ";" in head:
            key, params = head.split(";", 1)
        else:
            key, params = head, ""
        key = key.upper()

        if key == "UID":
            current["uid"] = value.strip()
        elif key == "SUMMARY":
            current["title"] = _unescape(value)
        elif key == "LOCATION":
            current["location"] = _unescape(value)
        elif key == "DESCRIPTION":
            current["notes"] = _unescape(value)[:500]
        elif key == "DTSTART":
            parsed = _parse_dt(params, value)
            if parsed:
                current["date"], current["time"] = parsed
    return events


# ------------------------------------------------------------------ fetching ---

def fetch_ics(url: str, timeout: int = FETCH_TIMEOUT) -> str:
    if url.startswith("webcal://"):
        url = "https://" + url[len("webcal://"):]
    req = urllib.request.Request(url, headers={"User-Agent": "ATLAS-Calendar/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


# ------------------------------------------------------------------- syncing ---

def apply_events(events: list[dict], source: str, path: Path = storage.DATA_FILE,
                 prune: bool = True) -> dict:
    """Upsert parsed events for one source into storage. Preserves done status and manual items."""
    items = storage._load(path)
    by_ext = {i.external_id: idx for idx, i in enumerate(items) if i.external_id}
    seen_ext = set()
    added = updated = removed = 0

    for ev in events:
        ext_id = ev["external_id"]
        seen_ext.add(ext_id)
        if ext_id in by_ext:
            idx = by_ext[ext_id]
            existing = items[idx]
            changed = (
                existing.title != ev["title"]
                or existing.date != ev["date"]
                or existing.time != ev["time"]
                or existing.location != ev["location"]
                or existing.notes != ev["notes"]
            )
            if changed:
                data = {
                    **existing.__dict__,
                    "title": ev["title"],
                    "date": ev["date"],
                    "time": ev["time"],
                    "location": ev["location"],
                    "notes": ev["notes"],
                    "updated_at": now_iso(),
                }
                items[idx] = Item(**data)
                updated += 1
        else:
            items.append(Item(
                title=ev["title"],
                date=ev["date"],
                time=ev["time"],
                location=ev["location"],
                notes=ev["notes"],
                source=source,
                external_id=ext_id,
                reminders_min_before=[30] if ev["time"] else [],
            ))
            added += 1

    if prune and events:
        kept = []
        for item in items:
            if item.source == source and item.external_id and item.external_id not in seen_ext:
                removed += 1
            else:
                kept.append(item)
        items = kept

    if added or updated or removed:
        storage._save(items, path)
    return {"source": source, "added": added, "updated": updated, "removed": removed, "total": len(events)}


def configured_feeds(settings: dict | None = None) -> list[tuple[str, str]]:
    settings = settings or config.load()
    feeds = []
    for source, key in (("canvas", "canvas_ics_url"), ("outlook", "outlook_ics_url")):
        url = str(settings.get(key) or "").strip()
        if url:
            feeds.append((source, url))
    return feeds


def sync_all(settings: dict | None = None, path: Path = storage.DATA_FILE) -> list[dict]:
    """Fetch and apply all configured feeds. Errors on one feed don't stop the others."""
    results = []
    for source, url in configured_feeds(settings):
        try:
            text = fetch_ics(url)
            events = parse_ics(text, source)
            res = apply_events(events, source, path=path)
            results.append(res)
            log.info("Synced %s: +%d ~%d -%d (%d events)",
                     source, res["added"], res["updated"], res["removed"], res["total"])
        except Exception as e:
            log.warning("Could not sync %s feed: %s", source, e)
            results.append({"source": source, "error": str(e)})
    return results


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    feeds = configured_feeds()
    if not feeds:
        print("No .ics feeds configured yet. Add canvas_ics_url and/or outlook_ics_url to data/config.json.")
        return
    for res in sync_all():
        if "error" in res:
            print(f"[{res['source']}] ERROR: {res['error']}")
        else:
            print(f"[{res['source']}] added={res['added']} updated={res['updated']} "
                  f"removed={res['removed']} (total={res['total']})")


if __name__ == "__main__":
    main()
