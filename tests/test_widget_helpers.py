from datetime import date, datetime

import pytest

from app import config, hotkey, singleton, widget_data, winutil
from app.models import Item


def test_widget_config_defaults_and_port(tmp_path):
    cfg = tmp_path / "missing.json"
    settings = config.load(cfg)
    for key in ("hotkey_open", "hotkey_hide", "hotkey_move",
                "widget_corner", "widget_margin", "widget_opacity"):
        assert key in settings
    assert settings["widget_corner"] == "bottom-left"
    assert singleton.WIDGET_PORT != singleton.SCHEDULER_PORT


@pytest.mark.parametrize("raw,expected", [
    ("10m", 600.0),
    ("2h", 7200.0),
    ("30s", 30.0),
    ("0", 0.0),
    ("-1", float("inf")),
    ("bad", 600.0),
])
def test_keep_alive_seconds(tmp_path, raw, expected):
    cfg = tmp_path / "config.json"
    cfg.write_text(f'{{"keep_alive": "{raw}"}}', encoding="utf-8")
    assert config.keep_alive_seconds(cfg) == expected


def test_parse_hotkey_valid_and_invalid():
    mods, vk = hotkey.parse_hotkey("Ctrl+Alt+Space")
    assert mods == (hotkey.MODIFIERS["ctrl"] | hotkey.MODIFIERS["alt"])
    assert vk == hotkey.KEYS["space"]

    mods, vk = hotkey.parse_hotkey("ctrl+alt+h")
    assert vk == ord("H")

    with pytest.raises(ValueError):
        hotkey.parse_hotkey("Space")
    with pytest.raises(ValueError):
        hotkey.parse_hotkey("Super+H")
    with pytest.raises(ValueError):
        hotkey.parse_hotkey("Ctrl+NotAKey")


def test_is_fullscreen_window():
    monitor = (0, 0, 1920, 1080)
    assert winutil.is_fullscreen_window((0, 0, 1920, 1080), monitor, has_caption=False)
    assert not winutil.is_fullscreen_window((0, 0, 1920, 1080), monitor, has_caption=True)
    assert not winutil.is_fullscreen_window((0, 0, 1200, 800), monitor, has_caption=False)


def test_widget_data_helpers():
    today = date(2026, 12, 21)
    now = datetime(2026, 12, 21, 9, 0)
    items = [
        Item(title="All day note", date="2026-12-21"),
        Item(title="Team sync", date="2026-12-21", time="10:00"),
        Item(title="Dentist", date="2026-12-22", time="14:30"),
        Item(title="Done thing", date="2026-12-21", time="08:00", status="done"),
    ]

    lines = widget_data.due_today_lines(items, today)
    assert lines == ["All day All day note", "10:00 AM Team sync"]
    assert widget_data.card_lines(lines, room=2) == lines
    assert widget_data.card_lines(["a", "b", "c"], room=2) == ["a", "+2 more"]

    weeks = widget_data.month_weeks(items, 2026, 12, today)
    assert all(len(row) == 7 for row in weeks)
    today_cells = [c for row in weeks for c in row if c.is_today]
    assert len(today_cells) == 1 and today_cells[0].day == today
    assert len(today_cells[0].events) == 3

    upcoming = widget_data.coming_up(items, now, limit=2)
    assert len(upcoming) == 2
    assert upcoming[0][0] == "All day note"
    assert upcoming[1][0] == "Team sync"

    assert widget_data.hotkey_lines("Ctrl+Alt+Space") == ("Ctrl + Alt", "+ Space")
    assert widget_data.hotkey_lines("Ctrl+K") == ("Ctrl + K", "")
    assert all(ev.id for ev in today_cells[0].events)


def test_backup_deduplication_and_cap(tmp_path):
    from datetime import timedelta
    from app.executor import BACKUPS_KEPT, Assistant

    cal = tmp_path / "calendar.json"
    cal.write_text('[{"v": 1}]', encoding="utf-8")
    clock = [datetime(2026, 12, 22, 10, 0, 0)]

    def tick():
        clock[0] += timedelta(seconds=1)
        return clock[0]

    bot = Assistant(lambda p, t: None, path=cal, now_fn=tick)
    bot._backup()
    bot._backup()  # identical bytes -> should be skipped
    assert len(list((tmp_path / "backups").glob("calendar-*.json"))) == 1

    for n in range(BACKUPS_KEPT + 3):
        cal.write_text(f'[{{"v": {n + 2}}}]', encoding="utf-8")
        bot._backup()

    assert len(list((tmp_path / "backups").glob("calendar-*.json"))) == BACKUPS_KEPT


def test_manual_item_with_location_visible_to_assistant(tmp_path):
    from types import SimpleNamespace
    from app import storage
    from app.executor import Assistant

    cal = tmp_path / "calendar.json"
    storage.add_item(
        Item(title="Study group", date="2026-12-23", time="14:00", location="Library 204", notes="Bring laptop"),
        path=cal,
    )
    loaded = storage.list_items(date="2026-12-23", path=cal)
    assert len(loaded) == 1
    assert loaded[0].location == "Library 204"
    assert loaded[0].notes == "Bring laptop"

    fake_parse = lambda phrase, today: SimpleNamespace(
        cmd={"action": "list", "title": None, "date_text": "tomorrow", "date": "2026-12-23", "time": None},
        notes=[], raw=None, seconds=0.0,
    )
    bot = Assistant(fake_parse, path=cal, now_fn=lambda: datetime(2026, 12, 22, 16, 0))
    reply = bot.handle("what do I have tomorrow")
    assert "Study group" in reply
