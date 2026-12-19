"""Desktop notifications (Windows toasts) that can neither freeze nor silently fail the scheduler.

    python -m app.notifier           send a test notification and say whether it worked
    pythonw -m app.notifier          the same, but hidden like the real scheduler (result goes to data/scheduler.log)
"""
import logging
import sys
import threading

log = logging.getLogger("atlas.scheduler.notify")      # a child of the scheduler's log
TIMEOUT_SECONDS = 15


def _show(title, message, result):
    try:
        from winotify import Notification
        Notification(app_id="Voice Calendar", title=title, msg=message, duration="long").show()
        result["ok"] = True
    except Exception:
        log.exception("The notification library failed")


def notify(title: str, message: str, timeout: float = TIMEOUT_SECONDS) -> bool:
    """Show a toast. Returns True if it was handed to Windows, False if it failed or took too long."""
    result = {}
    worker = threading.Thread(target=_show, args=(title, message, result), daemon=True)
    worker.start()
    worker.join(timeout)
    if worker.is_alive():
        log.error("Notification timed out after %ss: %s", timeout, title)
        return False
    if result.get("ok"):
        log.info("Notification handed to Windows: %s", title)
        return True
    print(f"\a[REMINDER] {title}: {message}")           # console fallback (invisible when hidden)
    return False


if __name__ == "__main__":
    from . import scheduler
    scheduler.setup_logging()
    sent = notify("A.T.L.A.S. test", "If you can read this, notifications work.")
    print("Handed to Windows. Did a toast appear?" if sent else "FAILED. See data/scheduler.log")