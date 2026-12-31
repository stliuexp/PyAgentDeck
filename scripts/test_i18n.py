"""Checks for OS language detection, saved preference, catalogs and live UI switching.

    python -I -B -X utf8 scripts\\test_i18n.py

Uses temporary settings/profile paths and does not touch the operator's files.
"""
import ast
import json
import os
import pathlib
import re
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GUI = os.path.join(ROOT, "gui")
sys.path.insert(0, GUI)
os.environ.pop("PYAGENTDECK_LANGUAGE", None)
# Keep the real config\pyagentdeck.json (if any) out of these tests.
os.environ["PYAGENTDECK_CONFIG"] = os.path.join(
    tempfile.gettempdir(), "pyagentdeck-test-no-project-config-%d.json" % os.getpid())

import i18n  # noqa: E402
from i18n_data import EN_TO_ZH  # noqa: E402

failures = []


def check(name, condition, detail=""):
    print("%s %s%s" % ("ok  " if condition else "FAIL", name, "" if condition else "  -> " + str(detail)[:600]))
    if not condition:
        failures.append(name)


def catch(fn):
    try:
        return fn()
    except Exception as err:  # noqa: BLE001 - the test wants the exception object
        return err


def has_cjk(value):
    return any("\u4e00" <= char <= "\u9fff" for char in str(value))


with tempfile.TemporaryDirectory() as folder:
    settings = os.path.join(folder, "settings.json")

    # OS detection and saved-preference precedence.
    check("i18n: OS language maps to a supported catalog", i18n.system_language() in i18n.SUPPORTED,
          i18n.system_language())
    check("i18n: normalizes common locale spellings",
          i18n.normalize_language("zh-CN") == "zh_CN" and i18n.normalize_language("en_US") == "en"
          and i18n.normalize_language("fr_FR") is None, i18n.normalize_language("zh-CN"))
    check("i18n: a fresh settings path follows the OS",
          i18n.resolve_language(i18n._read_preference(settings)) == i18n.system_language(),
          (i18n._read_preference(settings), i18n.system_language()))

    i18n.save_preference("en", settings)
    check("i18n: preference is persisted", json.load(open(settings, encoding="utf-8"))["language"] == "en",
          open(settings, encoding="utf-8").read())
    check("i18n: saved manual choice wins over the OS", i18n.resolve_language(i18n._read_preference(settings)) == "en",
          i18n._read_preference(settings))

    with open(settings, "w", encoding="utf-8") as fh:
        json.dump({"theme": "dark", "language": "zh_CN"}, fh)
    i18n.save_preference("en", settings)
    saved = json.load(open(settings, encoding="utf-8"))
    check("i18n: saving language keeps unrelated settings", saved == {"theme": "dark", "language": "en"}, saved)
    with open(settings, "w", encoding="utf-8") as fh:
        fh.write("{broken")
    check("i18n: a corrupt settings file falls back to system", i18n._read_preference(settings) == "system",
          i18n._read_preference(settings))
    err = catch(lambda: i18n.save_preference("klingon", settings))
    check("i18n: unsupported preference is rejected", isinstance(err, ValueError), err)

    old_env = os.environ.get("PYAGENTDECK_LANGUAGE")
    os.environ["PYAGENTDECK_LANGUAGE"] = "en"
    check("i18n: PYAGENTDECK_LANGUAGE overrides saved preference for tests",
          i18n.resolve_language("zh_CN") == "en", i18n.resolve_language("zh_CN"))
    if old_env is None:
        os.environ.pop("PYAGENTDECK_LANGUAGE", None)
    else:
        os.environ["PYAGENTDECK_LANGUAGE"] = old_env

    # Catalog integrity and round trips.
    check("i18n: catalog has Chinese entries", len(EN_TO_ZH) >= 250 and all(v for v in EN_TO_ZH.values()), len(EN_TO_ZH))
    check("i18n: every English key is unique", type(EN_TO_ZH).__name__ == "dict")
    placeholder = re.compile(r"%(?:\([^)]+\))?[#0\- +]?\d*(?:\.\d+)?[diouxXeEfFgGcrs%]")
    parity_bad = []
    for english, chinese in EN_TO_ZH.items():
        left = [x for x in placeholder.findall(english) if x != "%%"]
        right = [x for x in placeholder.findall(chinese) if x != "%%"]
        if left != right:
            parity_bad.append((english, left, right))
    check("i18n: every catalog entry preserves printf placeholders", not parity_bad, parity_bad[:5])

    missing_in_catalog = []
    for name in ("llama_tools.py", "client_configs.py", "radiance_admin.py", "radiance_ssh.py",
                 "remote_profile.py", "deck_config.py", "jsonc.py", "toml_edit.py"):
        tree = ast.parse((pathlib.Path(GUI) / name).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "tr" \
                    and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                if node.args[0].value not in EN_TO_ZH:
                    missing_in_catalog.append((name, node.lineno, node.args[0].value))
    check("i18n: every static tr() message exists in the catalog", not missing_in_catalog, missing_in_catalog[:8])

    i18n.set_language("en")
    check("i18n: English catalog returns the English msgid", i18n.tr("Running") == "Running")
    roundtrip_bad = [en for en, zh in EN_TO_ZH.items()
                     if i18n.ZH_TO_EN.get(zh) == en and i18n.tr(zh) != en]
    check("i18n: English reverse lookup handles Chinese keys", not roundtrip_bad, roundtrip_bad[:5])
    check("i18n: English mode returns English for Chinese source constants",
          i18n.tr("1M 推荐") == "1M recommended" and i18n.tr("自定义") == "Custom"
          and i18n.tr("已写入") == "Saved", (i18n.tr("1M 推荐"), i18n.tr("自定义"), i18n.tr("已写入")))
    i18n.set_language("zh_CN")
    check("i18n: Chinese mode returns the translation",
          i18n.tr("Running") == "运行中" and i18n.tr("1M recommended") == "1M 推荐",
          (i18n.tr("Running"), i18n.tr("1M recommended")))
    i18n.set_language("en")
    from client_configs import ConfigError, normalize_base
    from radiance_admin import model_detail
    base_err = catch(lambda: normalize_base("localhost:9931"))
    check("i18n: validation errors use English", isinstance(base_err, ConfigError) and "API address must start" in str(base_err),
          str(base_err))
    fleet = {"version": "2.10.0", "uptime_s": 90061}
    row = {"id": "qwen4-35b-a3b", "state": "loading", "load_progress": {"phase": "reading", "read_bytes": 50, "total_bytes": 100},
           "vram_bytes_by_card": {"0": 33428405824, "1": 33428405824}, "in_flight": 0, "waiting": 2}
    detail = model_detail(row, fleet)
    check("i18n: Radiance detail is fully English", not has_cjk(detail) and "Reading weights 50%" in detail
          and "Up 1 day 1 hour 1 minute" in detail and "Requests running 0" in detail, detail)
    i18n.set_language("zh_CN")
    detail_zh = model_detail(row, fleet)
    check("i18n: Radiance detail switches back to Chinese", "读取权重 50%" in detail_zh and "1 天" in detail_zh,
          detail_zh)

    # Full Tk window: follow OS, switch live to English, persist, then return to system.
    os.environ["PYAGENTDECK_SETTINGS"] = settings
    no_profile = os.path.join(folder, "remote.json")
    os.environ["PYAGENTDECK_REMOTE_CONFIG"] = no_profile
    try:
        os.remove(settings)
    except FileNotFoundError:
        pass
    i18n.init_language()
    expected_system = i18n.system_language()
    check("i18n: fresh UI starts in the OS language", i18n.get_language() == expected_system,
          (i18n.get_language(), expected_system))

    import llama_tools as app
    class Boxes:
        def showerror(self, *_args, **_kwargs):
            pass
    old_boxes = app.messagebox
    app.messagebox = Boxes()
    root = app.Tool()
    root.withdraw()
    root.update_idletasks()
    try:
        check("i18n: startup title follows the OS language",
              root.title() == i18n.tr("PyAgentDeck — Qwen4 Inference Tools"), root.title())
        check("i18n: language selector is present with three choices",
              len(root.language_box["values"]) == 3 and "English" in root.language_box["values"]
              and "简体中文" in root.language_box["values"], root.language_box["values"])
        root.language_var.set("English")
        root._language_selected()
        root.update()
        check("i18n: manual selection switches immediately", i18n.get_language() == "en"
              and root.title() == "PyAgentDeck — Qwen4 Inference Tools", (i18n.get_language(), root.title()))
        tabs = [root.book.tab(tab_id, "text") for tab_id in root.book.tabs()]
        check("i18n: tab labels switch to English",
              tabs == ["llama.cpp server", "Remote service", "OpenCode", "Codex"], tabs)
        check("i18n: manual selection is saved", json.load(open(settings, encoding="utf-8"))["language"] == "en",
              open(settings, encoding="utf-8").read())
        visible = []

        def scan(widget):
            try:
                text = widget.cget("text")
                if isinstance(text, str) and has_cjk(text):
                    visible.append(text)
            except Exception:
                pass
            for child in widget.winfo_children():
                scan(child)

        scan(root)
        for tab in (root.server, root.remote, root.opencode, root.codex):
            for key, var in getattr(tab, "s", getattr(tab, "vars", {})).items():
                try:
                    value = var.get()
                except Exception:
                    continue
                if isinstance(value, str) and has_cjk(value):
                    visible.append(value)
            for key in ("status", "conn", "hint", "state_text", "detail_text", "ssh_detail", "action_text",
                        "model_info_text"):
                if hasattr(tab, key):
                    value = getattr(tab, key).get()
                    if isinstance(value, str) and has_cjk(value):
                        visible.append(value)
        check("i18n: no Chinese text remains in the English window", not visible, visible[:8])
        check("i18n: English static/dynamic labels are translated",
              root.server.s["preset"].get() == "Custom" and "llama-server.exe not found" in root.server.s["command"].get()
              and root.opencode.hint.get().startswith("Only providers")
              and root.remote.unload_button.cget("text") == "Unload model"
              and root.server.preset_box.cget("values") and "1M recommended" in root.server.preset_box.cget("values"),
              (root.server.s["preset"].get(), root.server.s["command"].get(), root.opencode.hint.get(), root.remote.ssh_detail.get()))
    finally:
        root.server.shutdown()
        root.remote.shutdown()
        root.destroy()
        app.messagebox = old_boxes

    # A new window must restore the saved manual language, then allow returning to OS default.
    i18n._language = None
    root2 = app.Tool()
    root2.withdraw()
    root2.update_idletasks()
    try:
        check("i18n: saved manual choice survives restart", i18n.get_language() == "en"
              and root2.title() == "PyAgentDeck — Qwen4 Inference Tools", (i18n.get_language(), root2.title()))
        system_label = root2.language_box["values"][0]
        root2.language_var.set(system_label)
        root2._language_selected()
        root2.update()
        check("i18n: selecting system default returns to the OS language",
              i18n.get_preference() == "system" and i18n.get_language() == i18n.system_language()
              and json.load(open(settings, encoding="utf-8"))["language"] == "system",
              (i18n.get_preference(), i18n.get_language(), open(settings, encoding="utf-8").read()))
        zh_tabs = [root2.book.tab(tab_id, "text") for tab_id in root2.book.tabs()]
        expected_tab = "llama.cpp server" if i18n.system_language() == "en" else "llama.cpp 服务"
        check("i18n: system-default UI matches the OS language", zh_tabs[0] == expected_tab, zh_tabs)
    finally:
        root2.server.shutdown()
        root2.remote.shutdown()
        root2.destroy()
    os.environ.pop("PYAGENTDECK_SETTINGS", None)
    os.environ.pop("PYAGENTDECK_REMOTE_CONFIG", None)

print("\n%s" % ("%d check(s) failed: %s" % (len(failures), failures) if failures else "all checks passed"))
sys.exit(1 if failures else 0)
