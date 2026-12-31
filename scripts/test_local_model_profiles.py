"""End-to-end PyAgentDeck test of the local Muse-Glimmer presets.

Selects each Muse preset in the real ServerTab, checks the generated command,
starts it through ServerTab.start(), verifies LAN /health, text and vision, then
stops it. The original config/pyagentdeck.json bytes are restored at the end.

Usage:
  python -B -X utf8 PyAgentDeck\\scripts\\test_local_model_profiles.py
"""
import base64
import json
import os
import socket
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)
GUI = os.path.join(PROJECT, "gui")
sys.path.insert(0, GUI)
import i18n  # noqa: E402
import llama_tools as app  # noqa: E402
from deck_config import default_config_path  # noqa: E402

CONFIG_PATH = default_config_path()
RESULT_PATH = os.path.join(PROJECT, "local-models-test-result.json")
IMAGE_PATH = os.path.join(os.path.dirname(PROJECT), "downloads", "muse-vision-test.png")


class Boxes:
    def __init__(self):
        self.events = []

    def showinfo(self, title, message, **kwargs):
        self.events.append({"kind": "info", "title": title, "message": message})

    def showerror(self, title, message, **kwargs):
        self.events.append({"kind": "error", "title": title, "message": message})
        raise RuntimeError("PyAgentDeck error dialog: %s: %s" % (title, message))

    def askyesno(self, title, message, **kwargs):
        self.events.append({"kind": "question", "title": title, "message": message})
        return True


def lan_ip():
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("192.168.30.1", 80))
        return probe.getsockname()[0]
    finally:
        probe.close()


def wait_for_model(root, tab, timeout=180):
    start = time.time()
    while time.time() - start < timeout:
        root.update()
        info = app.probe(8080, timeout=0.8)
        if info and info.get("model") == "muse-glimmer-1.5-30b-abliterated":
            return info, round(time.time() - start, 2)
        time.sleep(0.4)
    raise RuntimeError("Muse model not healthy within %ss; status=%r log-tail=%r" % (
        timeout, tab.s["status"].get(), tab.log_view.get("end-50l", "end")[:3000]))


def wait_for_stop(timeout=30):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if app.probe(8080, timeout=0.5) is None:
            return
        time.sleep(0.4)
    raise RuntimeError("server still answers on 8080 after stop()")


def chat(messages, max_tokens=512):
    payload = {"model": "muse-glimmer-1.5-30b-abliterated", "messages": messages,
               "temperature": 0.0, "top_k": 1, "top_p": 1.0, "max_tokens": max_tokens,
               "reasoning_effort": "low", "stream": False}
    req = urllib.request.Request("http://127.0.0.1:8080/v1/chat/completions",
                                 data=json.dumps(payload).encode("utf-8"),
                                 headers={"Content-Type": "application/json; charset=utf-8"}, method="POST")
    with urllib.request.urlopen(req, timeout=300) as response:
        return json.loads(response.read().decode("utf-8"))


def get_json(url, timeout=10):
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


original_config = open(CONFIG_PATH, "rb").read()
boxes = Boxes()
old_boxes = app.messagebox
app.messagebox = boxes
result = {"ok": False, "checks": {}, "lan_ip": lan_ip()}
root = None
try:
    root = app.Tool()
    root.withdraw()
    root.update()
    tab = root.server

    tab.select_model(app.MODEL_MUSE)
    root.update()
    assert tab.s["model"].get() == app.MODEL_MUSE, tab.s["model"].get()
    assert tab.model_box.get() == i18n.tr(app.MODELS[app.MODEL_MUSE]["label"]), tab.model_box.get()
    muse_choices = list(tab.preset_box.cget("values"))
    assert i18n.tr("128K BF16（本机）") in muse_choices, muse_choices
    assert i18n.tr("128K Q8_0（本机）") in muse_choices, muse_choices
    assert i18n.tr("1M 双卡 BF16（本机）") in muse_choices, muse_choices
    assert i18n.tr("1M 双卡 Q8_0（本机）") in muse_choices, muse_choices
    assert i18n.tr("128K 单卡（本机）") not in muse_choices, muse_choices
    assert tab.s["preset"].get() == i18n.tr("128K BF16（本机）"), tab.s["preset"].get()

    for preset_name, expected_profile, expected_ctx in (
            ("128K BF16（本机）", "muse-glimmer-bf16", 131072),
            ("128K Q8_0（本机）", "muse-glimmer-q8_0", 131072),
            ("1M 双卡 BF16（本机）", "muse-glimmer-bf16", 1048576),
            ("1M 双卡 Q8_0（本机）", "muse-glimmer-q8_0", 1048576)):
        tab.s["preset"].set(i18n.tr(preset_name))
        tab.apply_preset()
        root.update()
        settings = tab.settings()
        assert settings["profile"] == expected_profile, settings
        assert settings["build"] == "b13844", settings
        assert settings["ctx"] == expected_ctx and settings["kv"] == "q8_0", settings
        assert settings["mtp"] is False and settings["cpu_moe"] == 0, settings
        assert settings["batch"] == 4096 and settings["ubatch"] == 2048, settings
        command = tab.s["command"].get()
        for required in ("-Build b13844", "-Ctx %d" % expected_ctx, "-KvType q8_0", "-ModelProfile " + expected_profile):
            assert required in command, (required, command)
        exe, args = app.resolve_command(app.serve_arguments(settings))
        assert exe.lower().endswith("llama-cuda\\b13844\\llama-server.exe"), exe
        assert args[args.index("--host") + 1] == "0.0.0.0", args
        assert args[args.index("--mmproj") + 1].lower().endswith("mmproj-muse-glimmer-1.5-30b-abliterated-%s.gguf" % (
            "bf16" if expected_profile.endswith("bf16") else "q8_0")), args
        expected_device = "Vulkan0" if expected_ctx <= 131072 else "Vulkan0,Vulkan1"
        expected_split = "none" if expected_ctx <= 131072 else "layer"
        assert "--device" in args and args[args.index("--device") + 1] == expected_device, args
        assert args[args.index("--split-mode") + 1] == expected_split, args
        assert args[args.index("--ctx-size") + 1] == str(expected_ctx), args
        saved_before = json.loads(original_config.decode("utf-8-sig"))
        started = time.time()
        tab.start()
        info, waited = wait_for_model(root, tab)
        status = ""
        for _ in range(50):
            root.update()
            status = tab.s["status"].get()
            if "运行中" in status or "Running" in status:
                break
            time.sleep(0.2)
        lan_health = get_json("http://%s:8080/health" % result["lan_ip"], timeout=10)
        assert lan_health.get("status") == "ok", lan_health
        text = chat([{"role": "user", "content": "Reply with exactly: MUSE_GUI_TEXT_OK"}])
        text_content = (text["choices"][0]["message"].get("content") or "").strip()
        with open(IMAGE_PATH, "rb") as fh:
            data_url = "data:image/png;base64," + base64.b64encode(fh.read()).decode("ascii")
        vision = chat([{"role": "user", "content": [
            {"type": "text", "text": "Read the black text at the bottom of the image. What is the four-digit number? Reply with only the digits."},
            {"type": "image_url", "image_url": {"url": data_url}}]}])
        vision_content = (vision["choices"][0]["message"].get("content") or "").strip()
        saved_after = json.loads(open(CONFIG_PATH, encoding="utf-8-sig").read())
        assert saved_after["llama_server"].get("profile") == expected_profile, saved_after
        result["checks"][preset_name] = {
            "profile": expected_profile, "settings": settings, "command": command,
            "ctx": expected_ctx, "device": expected_device, "split_mode": expected_split,
            "exe": exe, "args": args, "started": True,
            "start_call_seconds": round(time.time() - started, 2), "health_after_seconds": waited,
            "probe": info, "status": status, "lan_health": lan_health, "lan_health_url": "http://%s:8080/health" % result["lan_ip"],
            "text": text_content, "text_ok": "MUSE_GUI_TEXT_OK" in text_content,
            "vision": vision_content, "vision_ok": "4821" in vision_content,
            "prompt_tps_text": text.get("timings", {}).get("prompt_per_second"),
            "predicted_tps_text": text.get("timings", {}).get("predicted_per_second"),
            "prompt_tps_vision": vision.get("timings", {}).get("prompt_per_second"),
            "predicted_tps_vision": vision.get("timings", {}).get("predicted_per_second"),
            "config_saved_profile": saved_after["llama_server"].get("profile"),
        }
        assert "MUSE_GUI_TEXT_OK" in text_content, text_content
        assert "4821" in vision_content, vision_content
        tab.stop(ask=False)
        wait_for_stop()
        root.update()
        time.sleep(0.4)

    # The model selector restricts the preset list both ways: picking Qwen4
    # hides Muse presets and applies the Qwen4 default preset/build.
    tab.model_box.set(i18n.tr(app.MODELS[app.MODEL_QWEN4]["label"]))
    tab._model_selected()
    root.update()
    assert tab.s["model"].get() == app.MODEL_QWEN4
    assert tab.s["preset"].get() == i18n.tr("128K 单卡（本机）"), tab.s["preset"].get()
    assert tab.s["build"].get() == "b13368" and tab.s["ctx"].get() == "131072"
    qwen_choices = list(tab.preset_box.cget("values"))
    assert i18n.tr("128K BF16（本机）") not in qwen_choices, qwen_choices
    assert i18n.tr("1M 双卡（本机）") in qwen_choices, qwen_choices
    result["model_selector_check"] = {
        "models": [i18n.tr(app.MODELS[mid]["label"]) for mid in app.MODEL_ORDER],
        "muse_presets": muse_choices, "qwen_presets": qwen_choices,
        "qwen_default_after_switch": tab.s["preset"].get(),
    }

    result["message_boxes"] = boxes.events
    result["ok"] = True
    print("LOCAL_MODELS_OK")
    for name, value in result["checks"].items():
        print("%s: health=%.2fs text_ok=%s vision_ok=%s text_tps=%.2f" % (
            name, value["health_after_seconds"], value["text_ok"], value["vision_ok"],
            value["predicted_tps_text"] or 0))
except Exception as exc:
    result["error"] = repr(exc)
    result["message_boxes"] = boxes.events
    import traceback
    traceback.print_exc()
    raise
finally:
    try:
        if root is not None:
            try:
                if root.server.alive():
                    root.server.stop(ask=False)
            except Exception:
                pass
            try:
                root.server.shutdown()
            except Exception:
                pass
            try:
                root.destroy()
            except Exception:
                pass
    finally:
        with open(CONFIG_PATH, "wb") as fh:
            fh.write(original_config)
        with open(RESULT_PATH, "w", encoding="utf-8") as fh:
            json.dump(result, fh, ensure_ascii=False, indent=2)
        app.messagebox = old_boxes
