"""Checks for the project-local config (config/pyagentdeck.json) and service detection.

    python -I -B -X utf8 scripts\\test_deck_config.py

Uses a throwaway local HTTP service and temporary files only; the real
config\\pyagentdeck.json and the operator's per-user profile are never touched.
"""
import contextlib
import io
import json
import os
import socket
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

os.environ["PYAGENTDECK_LANGUAGE"] = "zh_CN"

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "gui"))
os.environ["PYAGENTDECK_CONFIG"] = os.path.join(
    tempfile.gettempdir(), "pyagentdeck-test-no-project-config-%d.json" % os.getpid())

import deck_config as dc  # noqa: E402
import i18n  # noqa: E402
import llama_tools as app  # noqa: E402
import remote_profile as rp  # noqa: E402

failures = []
MODEL = "qwen4-35b-a3b"
KEY = "config-secret"
BUILD = "b13368"


def check(name, condition, detail=""):
    print("%s %s%s" % ("ok  " if condition else "FAIL", name, "" if condition else "  -> " + str(detail)[:500]))
    if not condition:
        failures.append(name)


def catch(fn):
    try:
        return fn()
    except Exception as err:  # noqa: BLE001 - the test wants the exception object
        return err


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def pump(window, seconds):
    end = time.time() + seconds
    while time.time() < end:
        window.update()
        time.sleep(0.03)


def wait_for(window, predicate, timeout=8.0):
    end = time.time() + timeout
    while time.time() < end:
        window.update()
        if predicate():
            return True
        time.sleep(0.03)
    return False


def launch_settings(**overrides):
    values = {"build": BUILD, "ctx": 131072, "kv": "q8_0", "mtp": True, "cpu_moe": 0,
              "batch": 4096, "ubatch": 2048, "verbose": False, "port": 9931}
    values.update(overrides)
    return values


# ---------------------------------------------------------------- shape and validation

i18n.set_language("en")  # the unit checks below look for English messages; Tool() reloads zh_CN from the env
default_override = os.environ.pop("PYAGENTDECK_CONFIG", None)
try:
    expected_default = os.path.join(ROOT, "config", "pyagentdeck.json")
    check("config: default path is <project>\\config\\pyagentdeck.json",
          os.path.normcase(dc.default_config_path()) == os.path.normcase(expected_default),
          dc.default_config_path())
    os.environ["PYAGENTDECK_CONFIG"] = os.path.join(tempfile.gettempdir(), "override.json")
    check("config: PYAGENTDECK_CONFIG overrides the path",
          dc.default_config_path() == os.environ["PYAGENTDECK_CONFIG"], dc.default_config_path())
finally:
    if default_override is None:
        os.environ.pop("PYAGENTDECK_CONFIG", None)
    else:
        os.environ["PYAGENTDECK_CONFIG"] = default_override

check("config: blank shape", dc.blank_config() == {"version": 1, "llama_server": None, "remote": None},
      dc.blank_config())
check("config: no llama_server section is allowed", dc.normalize_llama_server(None) is None)
partial = dc.normalize_llama_server({"port": 8081, "build": " b1 "})
check("config: a partial llama_server section takes project defaults",
      partial == launch_settings(build="b1", port=8081, kv="f16", mtp=False), partial)

for name, bad, needle in (
        ("kv", {"kv": "q2_k"}, "KV type"),
        ("negative ctx", {"ctx": 0}, "Context"),
        ("port zero", {"port": 0}, "Port"),
        ("port too large", {"port": 65536}, "Port"),
        ("cpu_moe too large", {"cpu_moe": 42}, "Expert layers"),
        ("ubatch over batch", {"batch": 4096, "ubatch": 5000}, "ubatch"),
        ("non-integer port", {"port": "80x"}, "integer"),
        ("non-boolean mtp", {"mtp": "yes"}, "true or false"),
        ("non-string build", {"build": 5}, "build"),
        ("non-object section", ["x"], "llama_server")):
    err = catch(lambda bad=bad: dc.normalize_llama_server(bad))
    check("config: rejects %s" % name, isinstance(err, dc.DeckConfigError) and needle in str(err), err)

check("config: non-object file is rejected",
      isinstance(catch(lambda: dc.normalize_config([])), dc.DeckConfigError))
check("config: remote section is validated by the profile rules",
      isinstance(catch(lambda: dc.normalize_config({"remote": {"ssh": {"port": 0}}})), dc.DeckConfigError))
check("config: unknown keys are dropped",
      dc.normalize_config({"extra": 1, "llama_server": {"unknown": 2}})["llama_server"]
      == launch_settings(build="", kv="f16", mtp=False),
      dc.normalize_config({"llama_server": {"unknown": 2}}))

# ---------------------------------------------------------------- files

with tempfile.TemporaryDirectory() as folder:
    path = os.path.join(folder, "config", "pyagentdeck.json")
    check("config: a missing file loads as None", dc.load_config(path) is None)
    saved = dc.save_config(path, {"llama_server": launch_settings(port=8081),
                                  "remote": {"base_url": "http://127.0.0.1:8081/v1", "api_key": KEY,
                                             "model": MODEL}})
    check("config: save creates the config directory and both sections",
          os.path.exists(path) and saved["remote"]["api_key"] == KEY and saved["llama_server"]["port"] == 8081,
          saved)
    loaded = dc.load_config(path)
    check("config: load reads back what save wrote", loaded == saved, loaded)

    dc.update_config(path, llama_server=launch_settings(port=9001))
    after = dc.load_config(path)
    check("config: updating llama_server keeps the remote section",
          after["llama_server"]["port"] == 9001 and after["remote"]["api_key"] == KEY
          and after["remote"]["model"] == MODEL, after)
    dc.update_config(path, remote={"base_url": "http://127.0.0.1:9001/v1", "api_key": "", "model": "other"})
    after = dc.load_config(path)
    check("config: updating remote keeps the llama_server section",
          after["remote"]["model"] == "other" and after["llama_server"]["port"] == 9001
          and after["remote"]["api_key"] == "", after)
    check("config: update returns the written document", after == dc.load_config(path))

    text = read(path)
    write(path, '{"version": 1, "llama_server": {"port": 1234}, "remote": {"api_key": "%s"' % KEY)
    err = catch(lambda: dc.load_config(path))
    check("config: broken JSON is reported with the path",
          isinstance(err, dc.DeckConfigError) and "is not valid JSON" in str(err) and path in str(err), err)
    err = catch(lambda: dc.update_config(path, llama_server=launch_settings()))
    check("config: update refuses to overwrite a broken file",
          isinstance(err, dc.DeckConfigError) and "api_key" in read(path), (err, read(path)))
    check("config: masked view hides the API key",
          dc._masked({"remote": {"api_key": KEY}})["remote"]["api_key"] == "***")

    example = dc.load_config(os.path.join(ROOT, "config", "pyagentdeck.example.json"))
    check("config: the tracked example template is valid",
          isinstance(example, dict) and example["llama_server"] and example["remote"]["model"], example)

# ---------------------------------------------------------------- reading a launch command

REAL_COMMAND = (
    '"C:\\ai_models\\runtime\\llama-b13368-vulkan\\llama-server.exe" --model "C:\\ai_models\\models\\Qwen4-35B-A3B-GGUF'
    '\\UD-Q4_K_XL\\Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf" --alias qwen4-35b-a3b --host 127.0.0.1 '
    '--port 8080 --ctx-size 131072 --parallel 1 --flash-attn on --cache-type-k q8_0 --cache-type-v q8_0 '
    '--load-mode mmap --lazy-mode on --override-tensor per_layer_token_embd=CPU --jinja --temp 1.0 '
    '--top-p 0.95 --top-k 20 --min-p 0.0 --device Vulkan0 --split-mode none --main-gpu 0 --gpu-layers 99 '
    '--fit off --spec-type draft-mtp --spec-draft-n-max 2 --mmproj "C:\\ai_models\\models\\mmproj-BF16.gguf"')
parsed = dc.parse_launch_command(REAL_COMMAND)
check("detect: launch command yields the running server's settings",
      parsed == launch_settings(port=8080), parsed)
check("detect: the probed port wins over --port",
      dc.parse_launch_command(REAL_COMMAND, fallback_port=18080)["port"] == 18080)
custom = dc.parse_launch_command(
    '"D:\\llama-b999\\llama-server.exe" --port 9931 --ctx-size 262144 -ctk f16 --n-cpu-moe 8 '
    '--batch-size 2048 --ubatch-size 1024 --verbose --spec-type=draft-mtp')
check("detect: explicit batch, ubatch, cpu_moe, kv, verbose and mtp flags",
      custom == launch_settings(build="b999", ctx=262144, mtp=True, kv="f16", cpu_moe=8, batch=2048, ubatch=1024,
                                verbose=True, port=9931), custom)
plain = dc.parse_launch_command('"C:\\llama-b1\\llama-server.exe" --port 1234')
check("detect: an absent MTP flag means MTP off", plain["mtp"] is False and plain["build"] == "b1", plain)
check("detect: build_from_path only accepts llama-b<digits>",
      dc.build_from_path("C:\\x\\llama-b13368-vulkan\\llama-server.exe") == "b13368"
      and dc.build_from_path("C:\\x\\llama-server.exe") == "", dc.build_from_path("C:\\x\\llama-server.exe"))


# ---------------------------------------------------------------- a fake running service

class Handler(BaseHTTPRequestHandler):
    def _send(self, status, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/health":
            self._send(200, {"status": "ok"})
        elif self.path == "/props":
            self._send(200, {
                "model_alias": MODEL, "build_info": BUILD + "-7b923e60a", "total_slots": 1,
                "default_generation_settings": {"n_ctx": 131072}, "modalities": {"vision": True, "video": True},
            })
        elif self.path == "/v1/models":
            self._send(200, {"object": "list", "data": [{"id": MODEL, "meta": {"n_ctx": 131072}}]})
        else:
            self._send(404, {"error": "not found"})

    def log_message(self, *_args):
        pass


server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
port = server.server_address[1]
base_url = "http://127.0.0.1:%d/v1" % port

try:
    detected = dc.detect_service(base_url)
    check("detect: service fields come from /props and /v1/models",
          detected["llama_server"] == launch_settings(build=BUILD, ctx=131072, port=port, kv="f16", mtp=False)
          and detected["remote"]["base_url"] == base_url and detected["remote"]["model"] == MODEL
          and detected["remote"]["api_key"] == "", detected)
    err = catch(lambda: dc.detect_service("ftp://127.0.0.1:1234", timeout=1.0))
    check("detect: a non-HTTP address is rejected",
          isinstance(err, dc.DeckConfigError) and "Invalid service address" in str(err), err)
    closed_port = 0
    with socket.socket() as probe_sock:
        probe_sock.bind(("127.0.0.1", 0))
        closed_port = probe_sock.getsockname()[1]
    err = catch(lambda: dc.detect_service("http://127.0.0.1:%d" % closed_port, timeout=1.0))
    check("detect: an address with no service is reported",
          isinstance(err, dc.DeckConfigError) and "No llama.cpp service answered" in str(err), err)

    with tempfile.TemporaryDirectory() as folder:
        target = os.path.join(folder, "nested", "pyagentdeck.json")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = dc.main(["--config", target, "--detect", base_url, "--write"])
        written = dc.load_config(target)
        check("cli: --detect --write saves both sections",
              code == 0 and written["llama_server"]["port"] == port and written["remote"]["model"] == MODEL
              and written["remote"]["base_url"] == base_url, (code, out.getvalue(), written))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = dc.main(["--config", target])
        check("cli: printing the config works and masks no empty key", code == 0 and MODEL in out.getvalue(), out.getvalue())
        write(target, "{broken")
        errout = io.StringIO()
        with contextlib.redirect_stderr(errout):
            code = dc.main(["--config", target])
        check("cli: a broken config exits with 1", code == 1 and "is not valid JSON" in errout.getvalue(), errout.getvalue())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = dc.main(["--config", os.path.join(folder, "missing.json")])
        check("cli: a missing config says so", code == 0 and "No project config at" in out.getvalue(), out.getvalue())

    # ------------------------------------------------ the window starts from the project config

    with tempfile.TemporaryDirectory() as folder:
        config_path = os.path.join(folder, "config", "pyagentdeck.json")
        dc.save_config(config_path, {
            "llama_server": launch_settings(build=BUILD, ctx=131072, kv="q8_0", mtp=True, port=port),
            "remote": {"base_url": base_url, "api_key": KEY, "model": MODEL},
        })
        os.environ["PYAGENTDECK_CONFIG"] = config_path
        os.environ["PYAGENTDECK_REMOTE_CONFIG"] = os.path.join(folder, "remote.json")
        os.environ["PYAGENTDECK_SETTINGS"] = os.path.join(folder, "settings.json")
        tool = app.Tool()
        tool.withdraw()
        try:
            pump(tool, 0.2)
            check("window: banner names the loaded project config",
                  tool.config_label.winfo_manager() == "pack"
                  and tool.config_text.get() == "已读取项目配置：%s" % config_path, tool.config_text.get())
            tab = tool.server
            check("window: llama_server fields are filled before the first refresh",
                  tab.s["build"].get() == BUILD and tab.s["ctx"].get() == "131072" and tab.s["kv"].get() == "q8_0"
                  and bool(tab.s["mtp"].get()) and tab.s["port"].get() == str(port)
                  and tab.s["batch"].get() == "4096" and tab.s["ubatch"].get() == "2048", {
                      k: v.get() for k, v in tab.s.items()})
            check("window: the configured build is selectable and the command preview is complete",
                  tab.build_choices == [BUILD]
                  and tab.s["command"].get() == "serve.cmd -Build %s -Ctx 131072 -Port %d -KvType q8_0" % (BUILD, port),
                  (tab.build_choices, tab.s["command"].get()))
            remote = tool.remote
            check("window: remote section is adopted and the tab reports where it came from",
                  remote.profile is not None and remote.profile["base_url"] == base_url
                  and remote.profile["model"] == MODEL and remote.profile["api_key"] == KEY
                  and remote.action_text.get() == "已从项目配置读取连接设置：%s" % config_path
                  and remote.vars["model"].get() == MODEL, (remote.profile, remote.action_text.get()))
            check("window: llama.cpp server tab sees the running service",
                  wait_for(tool, lambda: tab.s["status"].get() == "运行中（不是本工具启动的）")
                  and MODEL in tab.s["detail"].get() and "上下文窗口 131,072" in tab.s["detail"].get(),
                  (tab.s["status"].get(), tab.s["detail"].get()))
            check("window: remote tab shows the llama.cpp fallback status",
                  wait_for(tool, lambda: remote.state_text.get() == "运行中（llama.cpp）")
                  and MODEL in remote.detail_text.get(), (remote.state_text.get(), remote.detail_text.get()))

            # Saving the remote tab updates the project config and keeps llama_server.
            remote.vars["model"].set("remote-model-2")
            remote.vars["api_key"].set("new-key")
            remote.save_and_connect()
            saved = dc.load_config(config_path)
            profile = rp.load_profile(os.environ["PYAGENTDECK_REMOTE_CONFIG"])
            check("save remote: config gets the new remote values, llama_server stays",
                  saved["remote"]["model"] == "remote-model-2" and saved["remote"]["api_key"] == "new-key"
                  and saved["remote"]["base_url"] == base_url
                  and saved["llama_server"]["ctx"] == 131072 and saved["llama_server"]["port"] == port, saved)
            check("save remote: the per-user profile stays in sync and the window reconnects",
                  profile is not None and profile["model"] == "remote-model-2" and profile["api_key"] == "new-key"
                  and remote.profile["model"] == "remote-model-2", (profile, remote.profile))

            # Saving the server tab updates llama_server and keeps the remote section.
            tab.s["ctx"].set("65536")
            tab.s["cpu_moe"].set("8")
            tab.save_to_config()
            saved = dc.load_config(config_path)
            check("save server: config gets the new launch fields, remote stays",
                  saved["llama_server"]["ctx"] == 65536 and saved["llama_server"]["cpu_moe"] == 8
                  and saved["llama_server"]["port"] == port and saved["llama_server"]["build"] == BUILD
                  and saved["remote"]["model"] == "remote-model-2" and saved["remote"]["api_key"] == "new-key", saved)
            check("save server: the window confirms where it wrote",
                  "启动参数已保存到" in tab.s["detail"].get() and config_path in tab.s["detail"].get(),
                  tab.s["detail"].get())
            check("save server: the command preview follows the edited fields",
                  "--n-cpu-moe 8" in tab.s["command"].get() and "-Ctx 65536" in tab.s["command"].get(),
                  tab.s["command"].get())
        finally:
            tool.server.shutdown()
            tool.remote.shutdown()
            tool.destroy()

    # ------------------------------------------------ precedence and a broken file

    with tempfile.TemporaryDirectory() as folder:
        config_path = os.path.join(folder, "config", "pyagentdeck.json")
        legacy_path = os.path.join(folder, "remote.json")
        dc.save_config(config_path, {"remote": {"base_url": base_url, "model": "from-config"}})
        rp.save_profile(legacy_path, {"base_url": base_url, "model": "from-legacy"})
        os.environ["PYAGENTDECK_CONFIG"] = config_path
        os.environ["PYAGENTDECK_REMOTE_CONFIG"] = legacy_path
        root = app.tk.Tk()
        root.withdraw()
        try:
            remote = app.RemoteTab(root)
            check("precedence: a remote section in the project config wins over the per-user profile",
                  remote.profile is not None and remote.profile["model"] == "from-config", remote.profile)
            remote.shutdown()
            remote.destroy()

            dc.save_config(config_path, {"llama_server": launch_settings()})  # no remote section
            remote = app.RemoteTab(root)
            check("precedence: without a remote section the per-user profile is used",
                  remote.profile is not None and remote.profile["model"] == "from-legacy", remote.profile)
            remote.shutdown()
            remote.destroy()

            os.environ.pop("PYAGENTDECK_REMOTE_CONFIG", None)
            remote = app.RemoteTab(root)
            check("precedence: without either a blank form is shown",
                  remote.profile is None and remote.vars["model"].get() == "", (remote.profile, remote.vars["model"].get()))
            remote.shutdown()
            remote.destroy()
        finally:
            root.destroy()

    with tempfile.TemporaryDirectory() as folder:
        config_path = os.path.join(folder, "config", "pyagentdeck.json")
        write(config_path, "{broken")
        os.environ["PYAGENTDECK_CONFIG"] = config_path
        os.environ["PYAGENTDECK_REMOTE_CONFIG"] = os.path.join(folder, "remote.json")
        os.environ["PYAGENTDECK_SETTINGS"] = os.path.join(folder, "settings.json")
        tool = app.Tool()
        tool.withdraw()
        try:
            pump(tool, 0.2)
            check("window: a broken config is reported in the banner, not raised",
                  tool.config_label.winfo_manager() == "pack"
                  and tool.config_text.get().startswith("项目配置出错：")
                  and "不是有效的 JSON" in tool.config_text.get() and config_path in tool.config_text.get(),
                  tool.config_text.get())
            check("window: a broken config leaves the tabs usable with defaults",
                  tool.server.s["status"].get() == "未运行" and tool.remote.profile is None
                  and tool.server.s["port"].get() == "9931", (tool.server.s["status"].get(), tool.remote.profile))
            # The runtime language switch must retranslate the banner as well.
            saved_language = os.environ.pop("PYAGENTDECK_LANGUAGE", None)
            try:
                tool.language_var.set("English")
                tool._language_selected()
                pump(tool, 0.1)
                check("window: the config banner switches language too",
                      tool.config_text.get().startswith("Project config error: ")
                      and config_path in tool.config_text.get(), tool.config_text.get())
            finally:
                if saved_language is not None:
                    os.environ["PYAGENTDECK_LANGUAGE"] = saved_language
        finally:
            tool.server.shutdown()
            tool.remote.shutdown()
            tool.destroy()
finally:
    server.shutdown()
    server.server_close()
    os.environ["PYAGENTDECK_CONFIG"] = os.path.join(
        tempfile.gettempdir(), "pyagentdeck-test-no-project-config-%d.json" % os.getpid())
    os.environ.pop("PYAGENTDECK_REMOTE_CONFIG", None)
    os.environ.pop("PYAGENTDECK_SETTINGS", None)

print("\n%s" % ("%d check(s) failed: %s" % (len(failures), failures) if failures else "all checks passed"))
sys.exit(1 if failures else 0)
