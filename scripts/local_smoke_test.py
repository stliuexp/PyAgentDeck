"""End-to-end smoke test for the workspace-local Qwen4 deployment in PyAgentDeck.

Uses PyAgentDeck's real Tool/ServerTab start() and stop() methods and the project
config. It starts the default local single-GPU 128K preset, sends a real chat
request, then starts the local dual-GPU 1M preset, checks /health + /props and
stops it. The original project config is restored afterwards.

Run from the workspace:
  python -X utf8 PyAgentDeck\\scripts\\local_smoke_test.py
"""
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
RESULT_PATH = os.path.join(PROJECT, "local-smoke-test-result.json")


class Boxes:
    """Non-blocking replacement for Tk message boxes."""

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


def wait_for_model(port, timeout, root=None):
    started = time.time()
    info = None
    while time.time() - started < timeout:
        if root is not None:
            root.update()
        info = app.probe(port, timeout=0.8)
        if info and info.get("model"):
            return info, round(time.time() - started, 2)
        time.sleep(0.5)
    raise RuntimeError("Model did not become healthy within %ss (last probe=%r)" % (timeout, info))


def wait_for_running_status(tab, root, timeout=8):
    deadline = time.time() + timeout
    status = ""
    while time.time() < deadline:
        root.update()
        status = tab.s["status"].get()
        if "运行中" in status or "Running" in status:
            return status
        time.sleep(0.2)
    return status


def wait_for_stop(port, timeout=30):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if app.probe(port, timeout=0.5) is None:
            return
        time.sleep(0.5)
    raise RuntimeError("Server still answers on port %d after stop()" % port)


def chat(prompt):
    payload = json.dumps({
        "model": "qwen4-35b-a3b",
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.0, "top_k": 1, "top_p": 1.0, "max_tokens": 32,
        "reasoning_effort": "off", "stream": False,
    }).encode("utf-8")
    request = urllib.request.Request(
        "http://127.0.0.1:8080/v1/chat/completions", data=payload,
        headers={"Content-Type": "application/json; charset=utf-8"}, method="POST")
    with urllib.request.urlopen(request, timeout=180) as response:
        result = json.loads(response.read().decode("utf-8"))
    return result["choices"][0]["message"].get("content", "")


def get_lan_ip():
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("192.168.30.1", 80))
        return probe.getsockname()[0]
    finally:
        probe.close()


def get_lan_health(ip):
    url = "http://%s:8080/health" % ip
    with urllib.request.urlopen(url, timeout=6) as response:
        return json.loads(response.read().decode("utf-8"))


original_config = open(CONFIG_PATH, "rb").read()
LAN_IP = get_lan_ip()
result = {"project": PROJECT, "config_path": CONFIG_PATH, "lan_ip": LAN_IP, "checks": {}}
boxes = Boxes()
old_boxes = app.messagebox
app.messagebox = boxes
root = None
try:
    root = app.Tool()
    root.withdraw()
    root.update()
    tab = root.server

    def snapshot(label):
        return {
            "model": tab.s["model"].get(),
            "model_box": tab.model_box.get(),
            "preset_display": tab.s["preset"].get(),
            "preset_msgid": i18n.to_msgid(tab.s["preset"].get()),
            "build": tab.s["build"].get(),
            "ctx": tab.s["ctx"].get(),
            "kv": tab.s["kv"].get(),
            "mtp": bool(tab.s["mtp"].get()),
            "cpu_moe": tab.s["cpu_moe"].get(),
            "batch": tab.s["batch"].get(),
            "ubatch": tab.s["ubatch"].get(),
            "port": tab.s["port"].get(),
            "command": tab.s["command"].get(),
            "gpu": tab.s["gpu"].get(),
        }

    result["checks"]["config_loaded_initially"] = snapshot("loaded_initially")
    # The GUI may have saved the 1M preset last time it started. Select the
    # local 128K single-GPU preset explicitly so this smoke is independent of
    # the last running preset, then check that it came from the project config.
    tab.s["preset"].set(i18n.tr("128K 单卡（本机）"))
    tab.apply_preset()
    root.update()
    assert tab.s["model"].get() == app.MODEL_QWEN4
    assert tab.model_box.get() == i18n.tr(app.MODELS[app.MODEL_QWEN4]["label"])
    result["checks"]["loaded_default"] = snapshot("loaded_default")
    assert tab.s["build"].get() == "b13368"
    assert tab.s["ctx"].get() == "131072"
    assert tab.s["kv"].get() == "q8_0"
    assert bool(tab.s["mtp"].get()) is True
    assert tab.s["cpu_moe"].get() == "0"
    assert tab.s["batch"].get() == "2048" and tab.s["ubatch"].get() == "512"
    assert tab.s["port"].get() == "8080"
    exe, args = app.resolve_command(app.serve_arguments(tab.settings()))
    assert exe.lower().endswith("llama-cuda\\b13368\\llama-server.exe"), exe
    assert "--device" in args and args[args.index("--device") + 1] == "Vulkan0", args
    assert args[args.index("--split-mode") + 1] == "none", args
    assert "--spec-type" in args and args[args.index("--spec-type") + 1] == "draft-mtp", args
    assert args[args.index("--host") + 1] == "0.0.0.0", args

    # Start the default 128K single-GPU model exactly as the Start button does.
    started = time.time()
    tab.start()
    info, waited = wait_for_model(8080, 180, root)
    root.update()
    answer = chat("Reply with exactly: PYAGENTDECK_START_OK")
    running_status = wait_for_running_status(tab, root)
    lan_health = get_lan_health(LAN_IP)
    result["checks"]["default_128k"] = {
        "started": True,
        "start_call_seconds": round(time.time() - started, 2),
        "health_after_seconds": waited,
        "probe": info,
        "status": running_status,
        "detail": tab.s["detail"].get(),
        "answer": answer,
        "answer_ok": "PYAGENTDECK_START_OK" in answer,
        "memory": tab.private,
        "host": "0.0.0.0",
        "lan_health_url": "http://%s:8080/health" % LAN_IP,
        "lan_health": lan_health,
    }
    assert lan_health.get("status") == "ok", lan_health
    assert "PYAGENTDECK_START_OK" in answer, answer
    tab.stop(ask=False)
    wait_for_stop(8080)
    root.update()
    time.sleep(0.5)

    # Check the command generated for every local preset (no model start yet).
    local_presets = [
        ("128K 单卡（本机）", "131072", "Vulkan0", "none"),
        ("256K 双卡（本机）", "262144", "Vulkan0,Vulkan1", "layer"),
        ("512K 双卡（本机）", "524288", "Vulkan0,Vulkan1", "layer"),
        ("1M 双卡（本机）", "1048576", "Vulkan0,Vulkan1", "layer"),
    ]
    preset_checks = {}
    for preset_name, ctx, device, split in local_presets:
        tab.s["preset"].set(i18n.tr(preset_name))
        tab.apply_preset()
        root.update()
        exe, args = app.resolve_command(app.serve_arguments(tab.settings()))
        assert args[args.index("--device") + 1] == device, (preset_name, args)
        assert args[args.index("--split-mode") + 1] == split, (preset_name, args)
        assert args[args.index("--ctx-size") + 1] == ctx, (preset_name, args)
        assert args[args.index("--host") + 1] == "0.0.0.0", args
        assert "--spec-type" in args and args[args.index("--spec-type") + 1] == "draft-mtp", args
        for required in ("--mmproj", "--jinja", "--override-tensor", "--flash-attn", "--load-mode", "--lazy-mode"):
            assert required in args, (preset_name, required)
        preset_checks[preset_name] = {
            "ctx": ctx, "device": device, "split": split,
            "input": snapshot("selected"),
        }
    result["checks"]["local_preset_commands"] = preset_checks

    # The loop above ended on the local dual-GPU 1M preset. Start it via the same path.
    result["checks"]["selected_1m"] = snapshot("selected_1m")
    assert tab.s["ctx"].get() == "1048576"
    assert bool(tab.s["mtp"].get()) is True
    assert tab.s["cpu_moe"].get() == "0"
    assert tab.s["kv"].get() == "q8_0"
    assert tab.s["batch"].get() == "2048" and tab.s["ubatch"].get() == "512"
    exe, args = app.resolve_command(app.serve_arguments(tab.settings()))
    assert args[args.index("--device") + 1] == "Vulkan0,Vulkan1", args
    assert args[args.index("--split-mode") + 1] == "layer", args
    assert args[args.index("--ctx-size") + 1] == "1048576", args
    assert "--spec-type" in args and args[args.index("--spec-type") + 1] == "draft-mtp", args

    started = time.time()
    tab.start()
    info, waited = wait_for_model(8080, 180, root)
    root.update()
    with urllib.request.urlopen("http://127.0.0.1:8080/props", timeout=15) as response:
        props = json.loads(response.read().decode("utf-8"))
    n_ctx = props["default_generation_settings"]["n_ctx"]
    answer = chat("Reply with exactly: PYAGENTDECK_1M_OK")
    running_status = wait_for_running_status(tab, root)
    lan_health = get_lan_health(LAN_IP)
    result["checks"]["local_1m"] = {
        "started": True,
        "start_call_seconds": round(time.time() - started, 2),
        "health_after_seconds": waited,
        "probe": info,
        "n_ctx": n_ctx,
        "status": running_status,
        "detail": tab.s["detail"].get(),
        "answer": answer,
        "answer_ok": "PYAGENTDECK_1M_OK" in answer,
        "memory": tab.private,
        "host": "0.0.0.0",
        "lan_health_url": "http://%s:8080/health" % LAN_IP,
        "lan_health": lan_health,
    }
    assert n_ctx == 1048576, n_ctx
    assert "PYAGENTDECK_1M_OK" in answer, answer
    assert lan_health.get("status") == "ok", lan_health
    tab.stop(ask=False)
    wait_for_stop(8080)
    root.update()

    result["message_boxes"] = boxes.events
    result["ok"] = True
    result["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    print("LOCAL_SMOKE_OK")
    print(json.dumps(result["checks"], ensure_ascii=False)[:2000])
except Exception as exc:
    result["ok"] = False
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
        with open(CONFIG_PATH, "wb") as handle:
            handle.write(original_config)
        with open(RESULT_PATH, "w", encoding="utf-8") as handle:
            json.dump(result, handle, ensure_ascii=False, indent=2)
        app.messagebox = old_boxes
