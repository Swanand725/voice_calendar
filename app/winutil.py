"""A few Windows-only helpers. Everywhere else they quietly do nothing."""
import ctypes
import os

GWL_STYLE, WS_CAPTION = -16, 0x00C00000
SHELL_CLASSES = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}


def is_fullscreen_window(window, monitor, has_caption: bool, tolerance: int = 1) -> bool:
    """True when a window covers its whole monitor and has no title bar (video, slideshow, game).
    A maximized ordinary window has a title bar, so it doesn't count."""
    covers = (window[0] <= monitor[0] + tolerance and window[1] <= monitor[1] + tolerance
              and window[2] >= monitor[2] - tolerance and window[3] >= monitor[3] - tolerance)
    return covers and not has_caption


def foreground_is_fullscreen() -> bool:
    if os.name != "nt":
        return False
    try:
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return False
        name = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(hwnd, name, 64)
        if name.value in SHELL_CLASSES:                      # the desktop and the taskbar
            return False

        class MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                        ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]

        rect = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        info = MONITORINFO()
        info.cbSize = ctypes.sizeof(MONITORINFO)
        user32.GetMonitorInfoW(user32.MonitorFromWindow(hwnd, 2), ctypes.byref(info))
        has_caption = bool(user32.GetWindowLongW(hwnd, GWL_STYLE) & WS_CAPTION)
        m = info.rcMonitor
        return is_fullscreen_window((rect.left, rect.top, rect.right, rect.bottom),
                                    (m.left, m.top, m.right, m.bottom), has_caption)
    except Exception:
        return False


def force_foreground(hwnd) -> None:
    """Windows often refuses to let a background program take focus; this asks more firmly."""
    if os.name != "nt":
        return
    try:
        user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
        foreground = user32.GetForegroundWindow()
        other = user32.GetWindowThreadProcessId(foreground, None) if foreground else 0
        mine = kernel32.GetCurrentThreadId()
        attached = bool(other and other != mine and user32.AttachThreadInput(other, mine, True))
        user32.ShowWindow(hwnd, 9)                            # SW_RESTORE
        user32.SetForegroundWindow(hwnd)
        user32.BringWindowToTop(hwnd)
        if attached:
            user32.AttachThreadInput(other, mine, False)
    except Exception:
        pass
