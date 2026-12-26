"""Tests for remote Radiance model/container control.

    python -I -B -X utf8 scripts\\test_remote_control.py

All HTTP and SSH activity is against throwaway local fakes; no real server,
key, or config file is touched.
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

os.environ["PYAGENTDECK_LANGUAGE"] = "zh_CN"
# Keep the real config\pyagentdeck.json (if any) out of these tests.
os.environ["PYAGENTDECK_CONFIG"] = os.path.join(
    tempfile.gettempdir(), "pyagentdeck-test-no-project-config-%d.json" % os.getpid())

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "gui"))

import llama_tools as app  # noqa: E402
import remote_profile as rp  # noqa: E402
from radiance_admin import (  # noqa: E402
    RadianceClient, RadianceError, admin_base, find_model, human_bytes, llama_props_detail, model_detail,
)
from radiance_ssh import SshDockerController, SshError  # noqa: E402

failures = []
KEY = "remote-control-test-key"
MODEL = "qwen4-35b-a3b"


def check(name, condition, detail=""):
    print("%s %s%s" % ("ok  " if condition else "FAIL", name, "" if condition else "  -> " + str(detail)[:500]))
    if not condition:
        failures.append(name)


def catch(fn):
    try:
        return fn()
    except Exception as err:  # noqa: BLE001 - the test needs the exception object
        return err


class FakeRadiance:
    def __init__(self):
        self.lock = threading.Lock()
        self.state = "resident"
        self.unload_mode = "ok"
        self.calls = []
        self.fail_auth = False
        self.llama_mode = False

    def reset(self):
        with self.lock:
            self.state = "resident"
            self.unload_mode = "ok"
            self.calls.clear()
            self.fail_auth = False
            self.llama_mode = False


fake = FakeRadiance()


class Handler(BaseHTTPRequestHandler):
    def _json(self, status, payload):
        body = json.dumps(payload).encode()
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            # The timeout test deliberately closes the socket before the fake replies.
            pass

    def _auth(self):
        if fake.fail_auth or self.headers.get("Authorization") != "Bearer " + KEY:
            self._json(401, {"error": {"message": "unauthorized"}})
            return False
        return True

    def do_GET(self):
        if self.path == "/props":
            if not self._auth():
                return
            self._json(200, {
                "model_alias": "muse-glimmer-1.5-30b",
                "model_path": "/srv/models/muse-glimmer/Muse-Glimmer-1.5-30B-INT4-Q4_K.gguf",
                "default_generation_settings": {"n_ctx": 131072},
                "total_slots": 1,
                "modalities": {"vision": True, "video": True, "audio": False},
                "chat_template_caps": {"reasoning_effort_levels": ["low", "medium", "high", "xhigh"]},
                "build_info": "b13683-test",
            })
            return
        if self.path == "/admin/fleet":
            if not self._auth():
                return
            if fake.llama_mode:
                self._json(404, {"error": {"message": "File Not Found"}})
                return
            row = {"id": MODEL, "state": fake.state, "in_flight": 0, "waiting": 2,
                   "vram_bytes_by_card": {"0": 33428405824, "1": 33428405824}}
            if fake.state == "loading":
                row["load_progress"] = {"phase": "reading", "read_bytes": 50, "total_bytes": 100}
            if fake.state == "failed":
                row.update(error="weights unavailable", error_code="weights_unavailable")
            self._json(200, {"version": "2.10.0", "uptime_s": 90061, "models": [row]})
            return
        if self.path == "/slow/admin/fleet":
            time.sleep(0.5)
            self._json(200, {"models": []})
            return
        self._json(404, {"error": {"message": "no such route " + self.path}})

    def do_POST(self):
        if not self._auth():
            return
        with fake.lock:
            fake.calls.append(self.path)
        if self.path == "/admin/models/%s/load?wait=0" % MODEL:
            with fake.lock:
                fake.state = "loading"
            self._json(202, {"id": MODEL, "state": "loading"})
            return
        if self.path == "/admin/models/%s/unload" % MODEL:
            mode = fake.unload_mode
            if mode == "ok":
                with fake.lock:
                    fake.state = "cold"
                self._json(200, {"id": MODEL, "state": "cold"})
            elif mode == "accepted":
                with fake.lock:
                    fake.state = "closing"
                self._json(202, {"id": MODEL, "state": "unloading"})
            elif mode == "pinned":
                self._json(409, {"error": {"message": "model is pinned; unpin it first"}})
            elif mode == "fail503":
                self._json(503, {"error": {"message": "device fence prevents unload"}})
            return
        self._json(404, {"error": {"message": "no such route " + self.path}})

    def log_message(self, *_args):
        pass


server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
base = "http://127.0.0.1:%d/v1" % server.server_address[1]
try:
    check("admin root strips /v1", admin_base(base) == "http://127.0.0.1:%d" % server.server_address[1],
          admin_base(base))
    check("admin root keeps a proxy prefix",
          admin_base("http://host:8000/prefix/v1/") == "http://host:8000/prefix", admin_base("http://host:8000/prefix/v1/"))
    bad_base = catch(lambda: admin_base("host:8000"))
    check("admin root rejects a non-HTTP address", isinstance(bad_base, RadianceError), bad_base)

    client = RadianceClient(base, KEY, timeout=2)
    fleet = client.fleet()
    row = find_model(fleet, MODEL)
    check("fleet: reads model state", row and row["state"] == "resident", fleet)
    detail = model_detail(row, fleet)
    check("fleet: detail formats memory, queue, version and uptime",
          "显存" in detail and "运行 0" in detail and "等待 2" in detail and "Radiance 2.10.0" in detail
          and "1 天" in detail, detail)
    check("bytes: formats GiB", human_bytes(33428405824) == "31.1 GiB", human_bytes(33428405824))
    wrong = catch(lambda: RadianceClient(base, "wrong", timeout=2).fleet())
    check("fleet: 401 becomes an auth error without echoing the key",
          isinstance(wrong, RadianceError) and wrong.kind == "auth" and "API Key" in str(wrong)
          and "wrong" not in str(wrong), (type(wrong).__name__, str(wrong)))
    missing = catch(lambda: RadianceClient("http://127.0.0.1:%d/nope/v1" % server.server_address[1], KEY).fleet())
    check("fleet: 404 is reported as unavailable admin interface",
          isinstance(missing, RadianceError) and missing.kind == "not_found", (type(missing).__name__, str(missing)))
    props = client.props()
    llama_detail = llama_props_detail(props)
    check("llama.cpp: /props is read with the same API key",
          props.get("model_alias") == "muse-glimmer-1.5-30b", props)
    check("llama.cpp: detail shows model, context, slots, inputs, reasoning and build",
          "muse-glimmer-1.5-30b" in llama_detail and "上下文：131072" in llama_detail and "槽位：1" in llama_detail
          and "输入：text, image, video" in llama_detail and "推理强度：low, medium, high, xhigh" in llama_detail
          and "b13683-test" in llama_detail, llama_detail)
    fake.llama_mode = True
    llama_admin = catch(lambda: client.fleet())
    check("llama.cpp: absent Radiance admin API is a 404 for fallback",
          isinstance(llama_admin, RadianceError) and llama_admin.kind == "not_found", (type(llama_admin).__name__, str(llama_admin)))

    fake.reset()
    result = client.load_model(MODEL)
    check("load: uses ?wait=0 and reports loading",
          result.get("state") == "loading" and fake.calls == ["/admin/models/%s/load?wait=0" % MODEL],
          (result, fake.calls))
    check("fleet: loading progress is explained", "读取权重" in model_detail(find_model(client.fleet(), MODEL), client.fleet()),
          model_detail(find_model(client.fleet(), MODEL), client.fleet()))

    fake.reset()
    fake.unload_mode = "ok"
    result = client.unload_model(MODEL)
    check("unload: 200 cold is returned", result.get("state") == "cold", result)
    fake.reset()
    fake.unload_mode = "accepted"
    result = client.unload_model(MODEL)
    check("unload: 202 unloading is returned", result.get("state") == "unloading", result)
    fake.reset()
    fake.unload_mode = "pinned"
    pinned = catch(lambda: client.unload_model(MODEL))
    check("unload: 409 keeps the server's pinned message",
          isinstance(pinned, RadianceError) and pinned.kind == "conflict" and "pinned" in str(pinned), str(pinned))
    fake.reset()
    fake.unload_mode = "fail503"
    unavailable = catch(lambda: client.unload_model(MODEL))
    check("unload: 503 becomes an unavailable error",
          isinstance(unavailable, RadianceError) and unavailable.kind == "unavailable", str(unavailable))
    fake.reset()
    fake.fail_auth = True
    denied = catch(lambda: client.load_model(MODEL))
    check("load: auth errors are mapped", isinstance(denied, RadianceError) and denied.kind == "auth", str(denied))
    fake.reset()

    slow = RadianceClient("http://127.0.0.1:%d/slow/v1" % server.server_address[1], KEY, timeout=0.1)
    timeout = catch(lambda: slow.fleet())
    check("fleet: timeout is reported as timeout", isinstance(timeout, RadianceError) and timeout.kind == "timeout",
          (type(timeout).__name__, str(timeout)))
finally:
    server.shutdown()
    server.server_close()


# ---------------------------------------------------------------- profile persistence

with tempfile.TemporaryDirectory() as folder:
    path = os.path.join(folder, "PyAgentDeck", "remote.json")
    check("profile: missing file is None", rp.load_profile(path) is None)
    profile = rp.blank_profile()
    profile.update(base_url="http://192.168.1.2:8000/v1/", api_key=KEY, model=MODEL)
    profile["ssh"].update(enabled=True, host="192.168.1.2", port=2222, user="stliu")
    saved = rp.save_profile(path, profile)
    loaded = rp.load_profile(path)
    check("profile: round-trips base/key/model and SSH settings",
          loaded == saved and loaded["base_url"] == "http://192.168.1.2:8000/v1/" and loaded["ssh"]["port"] == 2222, loaded)
    check("profile: writes one file only, no key backup", os.path.exists(path) and not os.path.exists(path + ".bak")
          and not os.path.exists(path + ".tmp"), os.listdir(os.path.dirname(path)))
    bad_port = dict(profile, ssh=dict(profile["ssh"], port=70000))
    check("profile: refuses an invalid SSH port", isinstance(catch(lambda: rp.normalize_profile(bad_port)), rp.ProfileError),
          bad_port)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("{broken")
    corrupt = catch(lambda: rp.load_profile(path))
    check("profile: corrupt JSON is reported", isinstance(corrupt, rp.ProfileError), corrupt)

    from client_configs import OPENCODE_DEFAULTS, write_opencode
    seeded = os.path.join(folder, "opencode.jsonc")
    write_opencode(seeded, dict(OPENCODE_DEFAULTS, base="http://192.168.1.2:8000", api_key=KEY, model=MODEL,
                               provider="radiance", name="seed"))
    with mock.patch.object(rp, "opencode_default_path", lambda: seeded), \
            mock.patch.object(rp, "codex_default_path", lambda: os.path.join(folder, "missing-codex.toml")):
        seed = rp.seed_profile()
    check("profile: seeds from a remote OpenCode config",
          seed["base_url"] == "http://192.168.1.2:8000/v1" and seed["api_key"] == KEY and seed["model"] == MODEL
          and seed["ssh"]["enabled"] is False and seed["ssh"]["host"] == "192.168.1.2", seed)


# ---------------------------------------------------------------- SSH controller

with tempfile.TemporaryDirectory() as folder:
    keyfile = os.path.join(folder, "pyagentdeck_radiance")
    known = os.path.join(folder, "known_hosts")
    with open(keyfile, "w", encoding="utf-8") as fh:
        fh.write("test key")
    with open(known, "w", encoding="utf-8") as fh:
        fh.write("host ssh-ed25519 AAAA\n")
    settings = {"enabled": True, "host": "192.168.30.228", "port": 22, "user": "stliu",
                "key_path": keyfile, "known_hosts_path": known}
    ctl = SshDockerController(settings)
    argv = ctl.command("status")
    check("ssh: uses strict, non-interactive public-key options",
          all(x in argv for x in ("BatchMode=yes", "IdentitiesOnly=yes", "StrictHostKeyChecking=yes",
                                  "PreferredAuthentications=publickey", "PasswordAuthentication=no",
                                  "ConnectTimeout=5", "LogLevel=ERROR")), argv)
    check("ssh: passes the key, target and fixed remote action",
          argv[argv.index("-i") + 1] == keyfile and "stliu@192.168.30.228" in argv
          and argv[-1] == "/usr/local/sbin/pyagentdeck-radiance status", argv)
    bad_action = catch(lambda: ctl.command("shutdown"))
    check("ssh: rejects non-whitelisted actions", isinstance(bad_action, SshError), bad_action)
    bad = dict(settings, host="-oProxyCommand=evil")
    check("ssh: rejects an option-shaped host", isinstance(catch(lambda: SshDockerController(bad).command("status")),
                                                          SshError), bad)
    no_key = dict(settings, key_path=os.path.join(folder, "missing"))
    check("ssh: reports a missing private key", isinstance(catch(lambda: SshDockerController(no_key).command("status")),
                                                         SshError), no_key)

    done = subprocess.CompletedProcess([], 0, stdout='{"ok":true,"state":"running","health":"healthy","exit_code":0}\n', stderr="")
    with mock.patch("radiance_ssh.subprocess.run", return_value=done) as run:
        payload = ctl.status()
    passed = run.call_args
    check("ssh: parses the remote JSON status", payload["state"] == "running" and payload["health"] == "healthy", payload)
    check("ssh: invokes subprocess without a shell",
          (passed.args[0][0].lower().endswith("ssh.exe") or passed.args[0][0].lower() == "ssh")
          and passed.kwargs.get("shell", False) is False, passed)
    failed = subprocess.CompletedProcess([], 1, stdout='{"ok":false,"error":"docker compose stop failed"}\n', stderr="")
    with mock.patch("radiance_ssh.subprocess.run", return_value=failed):
        err = catch(lambda: ctl.stop())
    check("ssh: preserves the helper's error", isinstance(err, SshError) and "docker compose stop failed" in str(err), str(err))
    denied = subprocess.CompletedProcess([], 255, stdout="", stderr="stliu@192.168.30.228: Permission denied (publickey).\n")
    with mock.patch("radiance_ssh.subprocess.run", return_value=denied):
        err = catch(lambda: ctl.status())
    check("ssh: explains public-key auth failure", isinstance(err, SshError) and err.kind == "auth", (type(err).__name__, str(err)))
    hostbad = subprocess.CompletedProcess([], 255, stdout="", stderr="Host key verification failed.\n")
    with mock.patch("radiance_ssh.subprocess.run", return_value=hostbad):
        err = catch(lambda: ctl.status())
    check("ssh: explains host-key verification failure", isinstance(err, SshError) and err.kind == "hostkey", str(err))
    with mock.patch("radiance_ssh.subprocess.run", side_effect=subprocess.TimeoutExpired("ssh", 1)):
        err = catch(lambda: ctl.start(timeout=1))
    check("ssh: reports timeouts", isinstance(err, SshError) and err.kind == "timeout", str(err))


# ---------------------------------------------------------------- the RemoteTab UI

class Boxes:
    def __init__(self, yes=False):
        self.yes, self.asked = yes, []

    def askyesno(self, title, message, **_):
        self.asked.append((title, message))
        return self.yes

    def showerror(self, *_args, **_kwargs):
        pass


with tempfile.TemporaryDirectory() as folder:
    os.environ["PYAGENTDECK_REMOTE_CONFIG"] = os.path.join(folder, "remote.json")
    answers = Boxes(False)
    old_boxes = app.messagebox
    app.messagebox = answers
    root = app.tk.Tk()
    root.withdraw()
    tab = app.RemoteTab(root)
    try:
        # Keep this test away from the polling thread: feed synthetic events to drain().
        tab.shutdown()
        tab.closing = threading.Event()
        tab.poll_id = tab.after(150, tab.drain)
        profile = rp.blank_profile()
        profile.update(base_url="http://192.168.1.2:8000/v1", api_key=KEY, model=MODEL)
        tab.profile = rp.normalize_profile(profile)
        tab._set_inputs(tab.profile)
        tab.generation = 7
        tab._render_status()
        tab._refresh_controls()

        def event(kind, payload):
            tab.events.put((tab.generation, kind, payload))
            tab.drain()

        resident = {"version": "2.10.0", "uptime_s": 90061, "models": [{
            "id": MODEL, "state": "resident", "in_flight": 1, "waiting": 0,
            "vram_bytes_by_card": {"0": 33428405824, "1": 33428405824}}]}
        event("fleet", resident)
        check("tab: resident status and buttons",
              tab.state_text.get() == "运行中" and str(tab.load_button["state"]) == "disabled"
              and str(tab.unload_button["state"]) == "normal" and str(tab.lamp.itemcget("lamp", "fill")) == app.GREEN,
              (tab.state_text.get(), tab.load_button["state"], tab.unload_button["state"]))
        check("tab: detail shows memory and queue", "显存" in tab.detail_text.get() and "运行 1" in tab.detail_text.get(),
              tab.detail_text.get())

        cold_row = dict(resident["models"][0], state="cold", in_flight=0, charge_bytes_per_card=33428405824)
        cold_row.pop("vram_bytes_by_card", None)
        cold = dict(resident, models=[cold_row])
        event("fleet", cold)
        check("tab: cold enables load, disables unload",
              "模型已卸载" in tab.state_text.get() and str(tab.load_button["state"]) == "normal"
              and str(tab.unload_button["state"]) == "disabled", tab.state_text.get())
        check("tab: cold no longer reports the old VRAM usage",
              "显存已释放" in tab.detail_text.get() and "31.1 GiB" not in tab.detail_text.get(), tab.detail_text.get())
        loading = dict(resident, models=[dict(resident["models"][0], state="loading",
                                               load_progress={"phase": "reading", "read_bytes": 50, "total_bytes": 100})])
        event("fleet", loading)
        check("tab: loading shows progress and disables load",
              tab.state_text.get() == "模型加载中…" and "读取权重 50%" in tab.detail_text.get()
              and str(tab.load_button["state"]) == "disabled" and str(tab.unload_button["state"]) == "normal",
              (tab.detail_text.get(), tab.load_button["state"]))
        closing_state = dict(resident, models=[dict(resident["models"][0], state="closing")])
        event("fleet", closing_state)
        check("tab: closing disables both model buttons",
              str(tab.load_button["state"]) == "disabled" and str(tab.unload_button["state"]) == "disabled",
              (tab.load_button["state"], tab.unload_button["state"]))
        failed_state = dict(resident, models=[dict(resident["models"][0], state="failed",
                                                   error="weights unavailable", error_code="weights_unavailable")])
        event("fleet", failed_state)
        check("tab: failed state explains the error and offers retry",
              tab.state_text.get() == "模型加载失败" and "weights_unavailable" in tab.detail_text.get()
              and str(tab.load_button["state"]) == "normal", (tab.state_text.get(), tab.detail_text.get()))
        event("fleet", {"models": []})
        check("tab: a missing model is named", "未找到模型" in tab.state_text.get(), tab.state_text.get())

        auth = RadianceError("API Key 不正确或没有管理权限（HTTP 401）", status=401, kind="auth")
        event("fleet_error", auth)
        check("tab: auth failure is visible and disables model actions",
              tab.state_text.get() == "认证失败" and str(tab.unload_button["state"]) == "disabled"
              and KEY not in tab.state_text.get() + tab.detail_text.get(), (tab.state_text.get(), tab.detail_text.get()))
        event("fleet_error", RadianceError("无法连接管理接口：refused", kind="network"))
        check("tab: network failure without SSH says API unreachable", tab.state_text.get() == "无法连接 API",
              tab.state_text.get())

        # SSH state and controls
        keyfile = os.path.join(folder, "key")
        known = os.path.join(folder, "known_hosts")
        with open(keyfile, "w", encoding="utf-8") as fh:
            fh.write("x")
        with open(known, "w", encoding="utf-8") as fh:
            fh.write("x")
        ssh_profile = rp.normalize_profile(dict(profile, ssh={"enabled": True, "host": "192.168.1.2", "port": 22,
                                                              "user": "stliu", "key_path": keyfile, "known_hosts_path": known}))
        tab.profile = ssh_profile
        tab._set_inputs(ssh_profile)
        event("fleet_error", RadianceError("无法连接管理接口：refused", kind="network"))
        event("ssh_status", {"ok": True, "state": "exited", "health": "none", "exit_code": 0})
        check("tab: stopped container shows via SSH and offers start",
              tab.state_text.get() == "容器已停止" and str(tab.start_button["state"]) == "normal"
              and str(tab.stop_button["state"]) == "disabled", (tab.state_text.get(), tab.start_button["state"]))
        event("ssh_status", {"ok": True, "state": "running", "health": "healthy", "exit_code": 0})
        check("tab: running container with API down offers stop",
              tab.state_text.get() == "容器运行中，但 API 不可达" and str(tab.stop_button["state"]) == "normal"
              and str(tab.start_button["state"]) == "disabled", (tab.state_text.get(), tab.stop_button["state"]))
        event("ssh_error", "SSH 公钥认证失败")
        check("tab: SSH error stays visible", "SSH" in tab.ssh_detail.get() and "公钥认证失败" in tab.ssh_detail.get(),
              tab.ssh_detail.get())

        # Confirmations and the post-action cooldown
        event("fleet", resident)
        tab.cooldown = False
        tab._refresh_controls()
        answers.yes = False
        tab.unload_model()
        check("tab: unload asks before acting", answers.asked and "运行 1" in answers.asked[-1][1] and tab.busy is None,
              answers.asked[-1] if answers.asked else "not asked")
        tab.stop_container()
        check("tab: container stop asks before acting", answers.asked and "OpenCode" in answers.asked[-1][1]
              and tab.busy is None, answers.asked[-1] if answers.asked else "not asked")
        recorded = []
        tab._start_action = lambda label, work, done: recorded.append((label, work, done))
        answers.yes = True
        tab.unload_model()
        tab.stop_container()
        check("tab: confirmed actions are dispatched", [x[0] for x in recorded] == ["正在卸载模型…", "正在停止 radiance-qwen4 容器…"],
              recorded)

        # A completed action waits for one fresh status poll before re-enabling buttons.
        del tab._start_action
        event("action_done", (True, "模型已卸载"))
        check("tab: action success cools down until status refresh",
              tab.cooldown and tab.action_text.get() == "模型已卸载" and str(tab.load_button["state"]) == "disabled",
              (tab.cooldown, tab.action_text.get(), tab.load_button["state"]))
        event("fleet", cold)
        check("tab: fresh fleet poll re-enables the next action", not tab.cooldown and str(tab.load_button["state"]) == "normal",
              (tab.cooldown, tab.load_button["state"]))
        event("action_done", (False, "操作冲突：model is pinned"))
        check("tab: action errors are shown and buttons can recover",
              not tab.cooldown and tab.busy is None and "pinned" in tab.action_text.get(), tab.action_text.get())

        muse_profile = rp.normalize_profile(dict(ssh_profile, model="muse-glimmer-1.5-30b"))
        old_profile = tab.profile
        tab.profile = muse_profile
        tab._set_inputs(muse_profile)
        event("llama_props", {
            "model_alias": "muse-glimmer-1.5-30b", "default_generation_settings": {"n_ctx": 131072}, "total_slots": 1,
            "modalities": {"vision": True, "video": True, "audio": False},
            "chat_template_caps": {"reasoning_effort_levels": ["low", "medium", "high", "xhigh"]},
            "build_info": "b13683-test",
        })
        check("tab: llama.cpp /props shows an online read-only status",
              tab.state_text.get() == "运行中（llama.cpp）" and "上下文：131072" in tab.detail_text.get()
              and "输入：text, image, video" in tab.detail_text.get()
              and str(tab.load_button["state"]) == "disabled" and str(tab.unload_button["state"]) == "disabled",
              (tab.state_text.get(), tab.detail_text.get()))
        check("tab: llama.cpp backend disables Radiance-only SSH buttons",
              str(tab.start_button["state"]) == "disabled" and str(tab.stop_button["state"]) == "disabled"
              and "systemd" in tab.ssh_detail.get(), tab.ssh_detail.get())
        tab.profile = old_profile
        tab._set_inputs(old_profile)
    finally:
        tab.shutdown()
        root.destroy()
        app.messagebox = old_boxes
    os.environ.pop("PYAGENTDECK_REMOTE_CONFIG", None)


# ---------------------------------------------------------------- real background poll/action flow

with tempfile.TemporaryDirectory() as folder:
    os.environ["PYAGENTDECK_REMOTE_CONFIG"] = os.path.join(folder, "remote.json")
    fake.reset()
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    profile_path = os.environ["PYAGENTDECK_REMOTE_CONFIG"]
    profile = rp.blank_profile()
    profile.update(base_url="http://127.0.0.1:%d/v1" % server.server_address[1], api_key=KEY, model=MODEL)
    rp.save_profile(profile_path, profile)
    root = app.tk.Tk()
    root.withdraw()
    old_boxes = app.messagebox
    app.messagebox = Boxes(True)
    tab = app.RemoteTab(root)

    def wait_for(predicate, timeout=6.0):
        end = time.time() + timeout
        while time.time() < end:
            root.update()
            if predicate():
                return True
            time.sleep(0.03)
        return False

    try:
        check("live-fake: poll thread loads fleet and shows resident",
              wait_for(lambda: tab.state_text.get() == "运行中" and not tab.busy), tab.state_text.get())
        tab.load_model()
        check("live-fake: clicking load reaches the fake admin API and shows loading",
              wait_for(lambda: fake.state == "loading" and tab.state_text.get() == "模型加载中…"
                       and tab.busy is None and not tab.cooldown), (fake.state, tab.state_text.get(), tab.busy))
        tab.unload_model()
        check("live-fake: clicking unload reaches the fake admin API and shows cold",
              wait_for(lambda: fake.state == "cold" and tab.state_text.get().startswith("模型已卸载")
                       and tab.busy is None and not tab.cooldown), (fake.state, tab.state_text.get(), tab.busy))
        check("live-fake: worker calls the exact admin actions",
              fake.calls == ["/admin/models/%s/load?wait=0" % MODEL, "/admin/models/%s/unload" % MODEL]
              or fake.calls[-2:] == ["/admin/models/%s/load?wait=0" % MODEL, "/admin/models/%s/unload" % MODEL],
              fake.calls)
    finally:
        tab.shutdown()
        root.destroy()
        app.messagebox = old_boxes
        server.shutdown()
        server.server_close()
    os.environ.pop("PYAGENTDECK_REMOTE_CONFIG", None)


# A llama.cpp-only server has no Radiance admin API; the poll thread must fall back to /props.
with tempfile.TemporaryDirectory() as folder:
    os.environ["PYAGENTDECK_REMOTE_CONFIG"] = os.path.join(folder, "remote.json")
    fake.reset()
    fake.llama_mode = True
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    profile = rp.blank_profile()
    profile.update(base_url="http://127.0.0.1:%d/v1" % server.server_address[1], api_key=KEY,
                   model="muse-glimmer-1.5-30b")
    rp.save_profile(os.environ["PYAGENTDECK_REMOTE_CONFIG"], profile)
    root = app.tk.Tk()
    root.withdraw()
    tab = app.RemoteTab(root)
    try:
        end = time.time() + 6
        while time.time() < end and tab.state_text.get() != "运行中（llama.cpp）":
            root.update()
            time.sleep(0.03)
        check("live-fake: Radiance 404 falls back to llama.cpp /props status",
              tab.state_text.get() == "运行中（llama.cpp）" and "muse-glimmer-1.5-30b" in tab.detail_text.get()
              and "上下文：131072" in tab.detail_text.get(),
              (tab.state_text.get(), tab.detail_text.get()))
        check("live-fake: llama.cpp fallback keeps model edit buttons disabled",
              str(tab.load_button["state"]) == "disabled" and str(tab.unload_button["state"]) == "disabled",
              (tab.load_button["state"], tab.unload_button["state"]))
    finally:
        tab.shutdown()
        root.destroy()
        server.shutdown()
        server.server_close()
    os.environ.pop("PYAGENTDECK_REMOTE_CONFIG", None)


print("\n%s" % ("%d check(s) failed: %s" % (len(failures), failures) if failures else "all checks passed"))
sys.exit(1 if failures else 0)
