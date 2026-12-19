import sys
import time
import types

from app import notifier


def fake_winotify(monkeypatch, show):
    class Notification:
        def __init__(self, **kwargs):
            pass

        def show(self):
            show()

    module = types.ModuleType("winotify")
    module.Notification = Notification
    monkeypatch.setitem(sys.modules, "winotify", module)


def test_a_shown_notification_reports_success(monkeypatch):
    fake_winotify(monkeypatch, lambda: None)
    assert notifier.notify("Title", "Message") is True


def test_a_failing_notification_reports_failure_instead_of_hiding_it(monkeypatch, capsys):
    def boom():
        raise RuntimeError("no toast for you")
    fake_winotify(monkeypatch, boom)
    assert notifier.notify("Title", "Message") is False
    assert "[REMINDER] Title: Message" in capsys.readouterr().out


def test_a_stuck_notification_cannot_freeze_the_caller(monkeypatch):
    fake_winotify(monkeypatch, lambda: time.sleep(2))
    started = time.time()
    assert notifier.notify("Title", "Message", timeout=0.2) is False
    assert time.time() - started < 1.5