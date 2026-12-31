"""End-to-end PyAgentDeck test for the native Qwen4 Ultra .strata profile.

Uses the real ServerTab model/preset selector, start()/stop(), the official
Strata Terminal HIP runtime and the local PLE/tokenizer companions. Sends real
text and image requests through the PyAgentDeck-started service on port 8080,
then restores the original config bytes.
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
WORKSPACE = os.path.dirname(PROJECT)
sys.path.insert(0, GUI)
import i18n  # noqa: E402
import llama_tools as app  # noqa: E402
from deck_config import default_config_path  # noqa: E402

CONFIG_PATH = default_config_path()
RESULT_PATH = os.path.join(PROJECT, "local-strata-test-result.json")
IMAGE_PATH = os.path.join(WORKSPACE, "downloads", "muse-vision-test.png")
MODEL_ID = "qwen4-35b-a3b-custom-qwen4-35b-a3b-ultra"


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


def wait_for_model(root, tab, timeout=300):
    start = time.time()
    info = None
    while time.time() - start < timeout:
        root.update()
        info = app.probe(8080, timeout=0.8)
        if info and info.get("model") == MODEL_ID:
            return info, round(time.time() - start, 2)
        time.sleep(0.4)
    raise RuntimeError("Strata Ultra not healthy within %ss; status=%r log=%r" % (
        timeout, tab.s["status"].get(), tab.log_view.get("end-80l", "end")[-5000:]))


def wait_for_stop(timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if app.probe(8080, timeout=0.5) is None:
            return
        time.sleep(0.4)
    raise RuntimeError("Strata service still answers on 8080 after stop()")


def chat(messages, max_tokens=256):
    payload = {"model": MODEL_ID, "messages": messages, "temperature": 0.0, "top_k": 1, "top_p": 1.0,
               "max_tokens": max_tokens, "reasoning_effort": "off", "stream": False}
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
    tab.model_box.set(i18n.tr(app.MODELS[app.MODEL_QWEN4_ULTRA]["label"]))
    tab._model_selected()
    root.update()
    assert tab.s["model"].get() == app.MODEL_QWEN4_ULTRA, tab.s["model"].get()
    assert tab.s["preset"].get() == i18n.tr("128K（Strata 本机）"), tab.s["preset"].get()
    assert tab.s["profile"].get() == app.MODEL_QWEN4_ULTRA, tab.s["profile"].get()
    choices = list(tab.preset_box.cget("values"))
    assert i18n.tr("128K（Strata 本机）") in choices and i18n.tr("128K 单卡（本机）") not in choices, choices
    settings = tab.settings()
    assert settings["build"] == "strata-hip" and settings["ctx"] == 131072, settings
    assert settings["profile"] == app.MODEL_QWEN4_ULTRA, settings
    command = tab.s["command"].get()
    for required in ("-Build strata-hip", "-Ctx 131072", "-KvType f16", "-ModelProfile " + app.MODEL_QWEN4_ULTRA):
        assert required in command, (required, command)
    exe, args = app.resolve_command(app.serve_arguments(settings))
    assert exe.lower().endswith("strata\\terminal\\current\\python\\python.exe"), exe
    assert args[0].lower().endswith("strata_service.py"), args
    for required, value in (("--context", "131072"), ("--port", "8080"), ("--access", "lan"), ("--mtp", "on"), ("--gpu", "0")):
        assert args[args.index(required) + 1] == value, (required, value, args)

    started = time.time()
    tab.start()
    info, waited = wait_for_model(root, tab)
    status = ""
    for _ in range(80):
        root.update()
        status = tab.s["status"].get()
        if "运行中" in status or "Running" in status:
            break
        time.sleep(0.2)
    lan_health = get_json("http://%s:8080/health" % result["lan_ip"], timeout=10)
    assert lan_health.get("status") == "ok" and lan_health.get("service") == "strata", lan_health
    assert lan_health.get("images") is True, lan_health
    text = chat([{"role": "user", "content": "Reply with exactly: STRATA_GUI_OK"}])
    text_content = (text["choices"][0]["message"].get("content") or "").strip()
    with open(IMAGE_PATH, "rb") as fh:
        data_url = "data:image/png;base64," + base64.b64encode(fh.read()).decode("ascii")
    vision = chat([{"role": "user", "content": [
        {"type": "text", "text": "Read the black text at the bottom of the image. What is the four-digit number? Reply with only the digits."},
        {"type": "image_url", "image_url": {"url": data_url}}]}])
    vision_content = (vision["choices"][0]["message"].get("content") or "").strip()
    saved_after = json.loads(open(CONFIG_PATH, encoding="utf-8-sig").read())
    result["checks"]["strata_128k"] = {
        "settings": settings, "command": command, "exe": exe, "args": args,
        "started": True, "start_call_seconds": round(time.time() - started, 2),
        "health_after_seconds": waited, "probe": info, "status": status,
        "lan_health": lan_health, "lan_health_url": "http://%s:8080/health" % result["lan_ip"],
        "text": text_content, "text_ok": "STRATA_GUI_OK" in text_content,
        "vision": vision_content, "vision_ok": "4821" in vision_content,
        "text_usage": text.get("usage"), "vision_usage": vision.get("usage"),
        "text_timings": text.get("timings"), "vision_timings": vision.get("timings"),
        "saved_profile": saved_after["llama_server"].get("profile"),
        "private_memory_reported": tab.private,
    }
    assert "STRATA_GUI_OK" in text_content, text_content
    assert "4821" in vision_content, vision_content
    assert saved_after["llama_server"].get("profile") == app.MODEL_QWEN4_ULTRA, saved_after
    before_stop_alive = tab.alive()
    tab.stop(ask=False)
    wait_for_stop()
    root.update()
    result["checks"]["strata_128k"]["alive_before_stop"] = before_stop_alive
    result["checks"]["strata_128k"]["alive_after_stop"] = tab.alive()
    assert before_stop_alive and not tab.alive(), (before_stop_alive, tab.alive())
    result["message_boxes"] = boxes.events
    result["ok"] = True
    print("STRATA_PROFILE_OK")
    v = result["checks"]["strata_128k"]
    print("ctx=%s health=%.2fs text=%r vision=%r status=%r" % (
        info.get("ctx"), waited, text_content, vision_content, status))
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
                else:
                    # Also remove a detached Strata runtime if the test failed
                    # after the supervisor had already exited.
                    try:
                        app.stop_strata_service()
                    except Exception:
                        pass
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
