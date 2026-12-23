"""Small user settings, read from data/config.json (optional; every key has a default).

Example data/config.json:
    {"model": "llama3.2:3b", "keep_alive": "10m"}

keep_alive is how long Ollama keeps the model in memory after your last command:
    "10m"  = ten minutes (default)    "24h" = a day    "-1" = never unload    "0" = unload right away
"""
import json
import re
from pathlib import Path

CONFIG_FILE = Path(__file__).resolve().parent.parent / "data" / "config.json"
DEFAULTS = {
    "model": "llama3.2:3b",
    "keep_alive": "10m",
    "hotkey_open": "Ctrl+Alt+A",
    "hotkey_hide": "Ctrl+Alt+H",
    "hotkey_move": "Ctrl+Alt+M",
    "widget_corner": "bottom-left",
    "widget_margin": 16,
    "widget_opacity": 0.95,
    "canvas_ics_url": "",
    "outlook_ics_url": "",
    "sync_interval_min": 30,
}


def load(path=CONFIG_FILE) -> dict:
    settings = dict(DEFAULTS)
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if isinstance(data, dict):
            settings.update({k: v for k, v in data.items() if v is not None})
    except (OSError, ValueError):
        pass                                   # no file, or unreadable: use the defaults
    return settings


def get(key, path=CONFIG_FILE):
    return load(path).get(key)


def keep_alive_value(path=CONFIG_FILE):
    """The keep_alive setting in the form Ollama expects (numbers as ints, durations as text)."""
    value = get("keep_alive", path)
    if isinstance(value, str) and re.fullmatch(r"-?\d+", value.strip()):
        return int(value)
    return value


def keep_alive_seconds(path=CONFIG_FILE) -> float:
    """The keep_alive setting in seconds (negative values mean never unload)."""
    value = keep_alive_value(path)
    if isinstance(value, (int, float)):
        return float("inf") if value < 0 else float(value)
    text = str(value).strip().lower()
    if text == "-1":
        return float("inf")
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([smh])", text)
    if m:
        amount = float(m.group(1))
        scale = {"s": 1, "m": 60, "h": 3600}[m.group(2)]
        return amount * scale
    return 600.0                               # safe default: 10 minutes