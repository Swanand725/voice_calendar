import json

from app import storage, sync
from app.models import Item


SAMPLE_CANVAS_ICS = "\r\n".join([
    "BEGIN:VCALENDAR",
    "VERSION:2.0",
    "BEGIN:VEVENT",
    "UID:event-assignment-101",
    "SUMMARY:Homework 4\\, Linear Algebra",
    "DTSTART;VALUE=DATE:20261224",
    "DESCRIPTION:Submit PDF on Canvas\\nShow all work",
    "END:VEVENT",
    "BEGIN:VEVENT",
    "UID:event-quiz-202",
    "SUMMARY:Midterm Review",
    " followed by Q&A",
    "DTSTART:20261225T180000",
    "LOCATION:Room 102",
    "END:VEVENT",
    "END:VCALENDAR",
])


def test_storage_load_ignores_unknown_fields(tmp_path):
    cal = tmp_path / "calendar.json"
    cal.write_text(json.dumps([{
        "title": "Future item",
        "date": "2026-12-24",
        "brand_new_future_field": "ignore-me",
    }]), encoding="utf-8")
    items = storage.list_items(path=cal)
    assert len(items) == 1
    assert items[0].title == "Future item"
    assert items[0].source == "yours"


def test_parse_ics_handles_unfolding_unescaping_and_dates():
    events = sync.parse_ics(SAMPLE_CANVAS_ICS, "canvas")
    assert len(events) == 2

    hw = events[0]
    assert hw["external_id"] == "canvas:event-assignment-101"
    assert hw["title"] == "Homework 4, Linear Algebra"
    assert hw["date"] == "2026-12-24"
    assert hw["time"] is None
    assert hw["notes"] == "Submit PDF on Canvas\nShow all work"

    review = events[1]
    assert review["title"] == "Midterm Reviewfollowed by Q&A"
    assert review["date"] == "2026-12-25"
    assert review["time"] == "18:00"
    assert review["location"] == "Room 102"


def test_parse_ics_utc_timestamp():
    ics = "\n".join([
        "BEGIN:VCALENDAR",
        "BEGIN:VEVENT",
        "UID:utc-1",
        "SUMMARY:Call",
        "DTSTART:20261226T153000Z",
        "END:VEVENT",
        "END:VCALENDAR",
    ])
    events = sync.parse_ics(ics, "outlook")
    assert len(events) == 1
    assert events[0]["source"] == "outlook"
    assert events[0]["time"] is not None


def test_apply_events_upserts_preserves_done_and_manual_items(tmp_path):
    cal = tmp_path / "calendar.json"
    storage.add_item(Item(title="Manual task", date="2026-12-24"), path=cal)

    events = sync.parse_ics(SAMPLE_CANVAS_ICS, "canvas")
    r1 = sync.apply_events(events, "canvas", path=cal)
    assert r1["added"] == 2 and r1["updated"] == 0 and r1["removed"] == 0

    # Mark one synced item done, then re-sync with updated title
    hw = next(i for i in storage.list_items(path=cal) if i.external_id == "canvas:event-assignment-101")
    storage.update_item(hw.id, path=cal, status="done")

    events_updated = [dict(events[0], title="Homework 4 (Extended)")]
    r2 = sync.apply_events(events_updated, "canvas", path=cal)
    assert r2["added"] == 0 and r2["updated"] == 1 and r2["removed"] == 1

    items = storage.list_items(path=cal)
    titles = {i.title for i in items}
    assert "Manual task" in titles
    assert "Homework 4 (Extended)" in titles
    hw_after = next(i for i in items if i.external_id == "canvas:event-assignment-101")
    assert hw_after.status == "done"

    # Empty feed should NOT wipe existing synced items
    r3 = sync.apply_events([], "canvas", path=cal)
    assert r3["removed"] == 0
    assert any(i.source == "canvas" for i in storage.list_items(path=cal))


def test_configured_feeds():
    assert sync.configured_feeds({"canvas_ics_url": "", "outlook_ics_url": "  "}) == []
    assert sync.configured_feeds({
        "canvas_ics_url": "https://canvas.example/feed.ics",
        "outlook_ics_url": "webcal://outlook.example/cal.ics",
    }) == [
        ("canvas", "https://canvas.example/feed.ics"),
        ("outlook", "webcal://outlook.example/cal.ics"),
    ]
