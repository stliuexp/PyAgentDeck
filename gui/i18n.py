"""Small runtime translation layer and language preference.

The source catalogs use English message IDs; the Simplified Chinese catalog is
in i18n_data.py.  Language selection follows, in order: the test/automation
environment override PYAGENTDECK_LANGUAGE, the saved manual choice, then the
operating system UI language.
"""
import ctypes
import json
import locale
import os
import sys

from i18n_data import EN_TO_ZH

SUPPORTED = ("en", "zh_CN")
PREFERENCE_VALUES = ("system",) + SUPPORTED
NATIVE_NAMES = {"en": "English", "zh_CN": "简体中文"}
ZH_TO_EN = {}
for _en, _zh in EN_TO_ZH.items():
    ZH_TO_EN.setdefault(_zh, _en)

_loaded = False
_preference = "system"
_language = None


def default_settings_path():
    override = os.environ.get("PYAGENTDECK_SETTINGS")
    if override:
        return override
    if os.environ.get("APPDATA"):
        return os.path.join(os.environ["APPDATA"], "PyAgentDeck", "settings.json")
    return os.path.join(os.path.expanduser("~"), ".config", "pyagentdeck", "settings.json")


def normalize_language(value):
    if not isinstance(value, str):
        return None
    value = value.strip().lower().replace("-", "_")
    if value.startswith("zh"):
        return "zh_CN"
    if value.startswith("en"):
        return "en"
    return None


def system_language():
    """Best-effort OS UI language, collapsed to the catalogs we ship."""
    if sys.platform == "win32":
        try:
            lang_id = ctypes.windll.kernel32.GetUserDefaultUILanguage()
            if (lang_id & 0x3FF) == 0x04:  # LANG_CHINESE
                return "zh_CN"
            return "en"
        except (AttributeError, OSError):
            pass
    candidate = None
    try:
        candidate = locale.getlocale()[0]
    except (ValueError, TypeError):
        pass
    candidate = candidate or os.environ.get("LC_ALL") or os.environ.get("LC_MESSAGES") \
        or os.environ.get("LANG") or ""
    detected = normalize_language(candidate)
    if detected:
        return detected
    return "en"


def _read_preference(path=None):
    path = path or default_settings_path()
    try:
        with open(path, encoding="utf-8-sig") as fh:
            raw = json.load(fh)
        value = raw.get("language") if isinstance(raw, dict) else None
        return value if value in PREFERENCE_VALUES else "system"
    except (OSError, ValueError):
        return "system"


def save_preference(preference, path=None):
    """Save only the language field, preserving other settings fields."""
    if preference not in PREFERENCE_VALUES:
        raise ValueError("unsupported language preference: %r" % (preference,))
    path = path or default_settings_path()
    existing = {}
    try:
        with open(path, encoding="utf-8-sig") as fh:
            raw = json.load(fh)
        if isinstance(raw, dict):
            existing = raw
    except (OSError, ValueError):
        pass
    existing["language"] = preference
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(existing, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(tmp, path)
    finally:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
    return preference


def _environment_language():
    return normalize_language(os.environ.get("PYAGENTDECK_LANGUAGE", ""))


def resolve_language(preference=None):
    override = _environment_language()
    if override:
        return override
    if preference is None:
        preference = _read_preference()
    if preference in SUPPORTED:
        return preference
    return system_language()


def _ensure_loaded():
    global _loaded, _preference, _language
    if not _loaded:
        _preference = _read_preference()
        _language = resolve_language(_preference)
        _loaded = True


def init_language():
    """Reload the saved preference and effective language for a fresh UI."""
    global _loaded, _preference, _language
    _preference = _read_preference()
    _language = resolve_language(_preference)
    _loaded = True
    return _language


def get_language():
    _ensure_loaded()
    return _language


def get_preference():
    _ensure_loaded()
    return _preference


def set_preference(preference):
    """Persist and apply a manual choice. Returns the effective language."""
    global _preference, _language, _loaded
    save_preference(preference)
    _preference = preference
    _loaded = True
    _language = _environment_language() or (preference if preference in SUPPORTED else system_language())
    return _language


def set_language(language):
    """Set the effective language for the current process (tests/dev helpers)."""
    global _language, _loaded
    value = normalize_language(language)
    if not value:
        raise ValueError("unsupported language: %r" % (language,))
    _language = value
    _loaded = True
    return value


def tr(message):
    """Translate an English or source-language (Chinese) catalog key to the active language."""
    if get_language() == "zh_CN":
        return EN_TO_ZH.get(message, message)
    return ZH_TO_EN.get(message, message)


def to_msgid(text):
    """Map a currently displayed string back to its English message ID."""
    if not isinstance(text, str):
        return None
    if text in EN_TO_ZH:
        return text
    return ZH_TO_EN.get(text)


def language_choices():
    """[(preference, display label)] using the current UI language."""
    system_name = NATIVE_NAMES[system_language()]
    return [
        ("system", "%s (%s)" % (tr("System default"), system_name)),
        ("en", NATIVE_NAMES["en"]),
        ("zh_CN", NATIVE_NAMES["zh_CN"]),
    ]


def preference_for_label(label):
    for preference, text in language_choices():
        if text == label:
            return preference
    return None


def retranslate_widgets(root):
    """Update text options of already-built Tk widgets that came from plain msgids."""
    import tkinter as tk
    from tkinter import ttk

    def walk(widget):
        yield widget
        for child in widget.winfo_children():
            yield from walk(child)

    for widget in walk(root):
        if isinstance(widget, ttk.Notebook):
            for tab_id in widget.tabs():
                key = to_msgid(widget.tab(tab_id, "text"))
                if key:
                    widget.tab(tab_id, text=tr(key))
        try:
            text = widget.cget("text")
        except tk.TclError:
            continue
        key = to_msgid(text)
        if key:
            try:
                widget.configure(text=tr(key))
            except tk.TclError:
                pass
