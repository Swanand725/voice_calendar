"""What the widget shows, worked out from the calendar items (no Qt in here, so it is easy to test)."""
from calendar import Calendar
from dataclasses import dataclass, field
from datetime import date, datetime

from .executor import _clock, _relative, _start   # the same wording the assistant uses

DAY_NAMES = ["SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT"]


@dataclass
class Event:
    title: str
    label: str            # "10:00 AM", or "" for an all-day item
    kind: str = "yours"   # "yours" or "canvas" (other sources later)
    done: bool = False
    id: str = ""


@dataclass
class Cell:
    day: date
    in_month: bool
    is_today: bool
    is_past: bool
    events: list = field(default_factory=list)


def _event(item) -> Event:
    return Event(item.title, _clock(item.time) if item.time else "",
                 getattr(item, "source", None) or "yours", item.status == "done",
                 getattr(item, "id", ""))


def month_weeks(items, year: int, month: int, today: date):
    """Rows of seven Cells, Sunday first, covering the whole month (and the edges of its neighbours)."""
    by_day = {}
    for item in items:
        by_day.setdefault(item.date, []).append(item)
    weeks = []
    for week in Calendar(firstweekday=6).monthdatescalendar(year, month):
        row = []
        for d in week:
            day_items = sorted(by_day.get(d.isoformat(), []), key=lambda i: (i.time is not None, i.time or ""))
            row.append(Cell(d, d.month == month, d == today, d < today, [_event(i) for i in day_items]))
        weeks.append(row)
    return weeks


def due_today_lines(items, today: date):
    """'10:00 AM Team meeting', 'All day Call mom' ... for everything still pending today."""
    due = [i for i in items if i.status == "pending" and i.date == today.isoformat()]
    due.sort(key=lambda i: (i.time is not None, i.time or ""))
    return [f"{_clock(i.time) if i.time else 'All day'} {i.title}" for i in due]


def card_lines(lines, room: int = 2):
    """Fit the day's items into the collapsed card: all of them if they fit, else one plus '+N more'."""
    if len(lines) <= room:
        return list(lines)
    return lines[: room - 1] + [f"+{len(lines) - (room - 1)} more"]


def coming_up(items, now: datetime, limit: int = 3):
    """The next few pending items: [(title, 'tomorrow · Wed 11:59 PM', kind), ...]."""
    today = now.date().isoformat()
    ahead = [i for i in items if i.status == "pending" and i.date >= today
             and (i.time is None or _start(i) >= now)]
    ahead.sort(key=lambda i: (i.date, i.time or ""))
    rows = []
    for i in ahead[:limit]:
        d = date.fromisoformat(i.date)
        when = f"{d:%a} {_clock(i.time)}" if i.time else "all day"
        rows.append((i.title, f"{_relative(i, now)} · {when}", getattr(i, "source", None) or "yours"))
    return rows


def hotkey_lines(hotkey: str):
    """'Ctrl+Alt+Space' -> ('Ctrl + Alt', '+ Space'), for the label inside the hotkey circle."""
    parts = [p.strip() for p in hotkey.split("+") if p.strip()]
    if len(parts) <= 2:
        return " + ".join(parts), ""
    return " + ".join(parts[:2]), "+ " + " + ".join(parts[2:])
