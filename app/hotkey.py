"""Global hotkeys on Windows, using the system's RegisterHotKey call.

It registers only the exact combinations you configure (it does not watch every key you type).
On other systems it does nothing, so the widget can still be developed and tested there.
"""
import os
import threading

MODIFIERS = {"alt": 0x1, "ctrl": 0x2, "control": 0x2, "shift": 0x4, "win": 0x8}
MOD_NOREPEAT = 0x4000
WM_HOTKEY, WM_QUIT = 0x0312, 0x0012
KEYS = {"space": 0x20, "enter": 0x0D, "tab": 0x09, "esc": 0x1B, "backspace": 0x08, "insert": 0x2D,
        "delete": 0x2E, "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
        "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28}
KEYS.update({f"f{n}": 0x6F + n for n in range(1, 13)})


def parse_hotkey(text: str):
    """'Ctrl+Alt+Space' -> (modifier flags, virtual-key code). Needs at least one modifier."""
    parts = [p.strip().lower() for p in text.split("+") if p.strip()]
    if len(parts) < 2:
        raise ValueError(f"'{text}' needs a modifier and a key, like Ctrl+Alt+Space")
    *mods, key = parts
    flags = 0
    for m in mods:
        if m not in MODIFIERS:
            raise ValueError(f"Unknown modifier '{m}' in '{text}'")
        flags |= MODIFIERS[m]
    if key in KEYS:
        return flags, KEYS[key]
    if len(key) == 1 and key.isalnum():
        return flags, ord(key.upper())
    raise ValueError(f"Unknown key '{key}' in '{text}'")


class HotkeyListener:
    def __init__(self, bindings: dict, on_hotkey, on_error=None):
        """bindings: {id: 'Ctrl+Alt+Space'}; on_hotkey(id) is called from a background thread."""
        self.bindings, self.on_hotkey = bindings, on_hotkey
        self.on_error = on_error or (lambda message: None)
        self._thread_id = None
        self._thread = None

    def start(self) -> bool:
        if os.name != "nt":
            self.on_error("Global hotkeys need Windows; they are off here.")
            return False
        self._thread = threading.Thread(target=self._run, name="atlas-hotkeys", daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        if os.name == "nt" and self._thread_id:
            import ctypes
            ctypes.windll.user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)

    def _run(self) -> None:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        self._thread_id = ctypes.windll.kernel32.GetCurrentThreadId()
        registered = []
        for ident, text in self.bindings.items():
            try:
                mods, vk = parse_hotkey(text)
            except ValueError as e:
                self.on_error(str(e))
                continue
            if user32.RegisterHotKey(None, ident, mods | MOD_NOREPEAT, vk):
                registered.append(ident)
            else:
                self.on_error(f"Could not register {text}; another program may already use it.")
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == WM_HOTKEY:
                self.on_hotkey(int(msg.wParam))
        for ident in registered:
            user32.UnregisterHotKey(None, ident)
