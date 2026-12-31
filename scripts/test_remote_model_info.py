"""Read model information from a pasted URL in the Remote service tab.

Uses a throwaway authenticated OpenAI-compatible /v1/models endpoint and
temporary config paths, so the user's real config is not touched.
"""
import json
import os
import sys
import tempfile
import threading
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

os.environ["PYAGENTDECK_LANGUAGE"] = "zh_CN"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "gui"))
import llama_tools as app  # noqa: E402
from client_configs import normalize_base  # noqa: E402

KEY = "remote-model-info-test-key"
IDS = ["qwen4-35b-a3b", "qwen4-ultra-strata"]
failures = []


def check(name, condition, detail=""):
    print("%s %s%s" % ("ok  " if condition else "FAIL", name, "" if condition else "  -> " + str(detail)[:500]))
    if not condition:
        failures.append(name)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.headers.get("Authorization") != "Bearer " + KEY:
            self.reply(401, {"error": "unauthorized"})
            return
        if self.path == "/v1/models":
            self.reply(200, {"object": "list", "data": [
                {"id": IDS[0], "object": "model", "owned_by": "remote", "meta": {"n_ctx": 1048576}},
                {"id": IDS[1], "object": "model", "owned_by": "strata", "max_model_len": 131072},
            ]})
        elif self.path == "/empty/v1/models":
            self.reply(200, {"object": "list", "data": []})
        elif self.path == "/only-admin/admin/fleet":
            self.reply(200, {"version": "2.10.0", "models": [
                {"id": "admin-only-model", "state": "resident", "context_length": 65536},
            ]})
        else:
            self.reply(404, {"error": "not found", "path": self.path})

    def reply(self, status, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
port = server.server_address[1]
base = "http://127.0.0.1:%d/v1" % port

# A copied endpoint link is accepted, and normalized back to its API base.
for endpoint in ("models", "chat/completions", "responses"):
    link = base + "/" + endpoint
    check("address: full %s link becomes the /v1 base" % endpoint,
          normalize_base(link) == base, (link, normalize_base(link)))
check("address: ordinary base and longer path still work",
          normalize_base("http://host:8080/api/v1/") == "http://host:8080/api/v1")
for endpoint in ("/admin", "/admin/fleet", "/props", "/health"):
    link = base + endpoint
    check("address: admin link %s also becomes the API base" % endpoint,
          normalize_base(link) == base, (link, normalize_base(link)))
check("address: an admin action URL with a reverse-proxy prefix is accepted",
      normalize_base("http://host:8080/prefix/admin/models/m/load?wait=0") == "http://host:8080/prefix/v1")

with tempfile.TemporaryDirectory() as folder:
    os.environ["PYAGENTDECK_CONFIG"] = os.path.join(folder, "pyagentdeck.json")
    os.environ["PYAGENTDECK_REMOTE_CONFIG"] = os.path.join(folder, "remote.json")
    os.environ["PYAGENTDECK_SETTINGS"] = os.path.join(folder, "settings.json")
    root = app.tk.Tk()
    root.withdraw()
    tab = None
    try:
        tab = app.RemoteTab(root)
        check("remote tab: Fetch model info button is present",
              tab.fetch_button.cget("text") == "读取模型信息", tab.fetch_button.cget("text"))
        grid = tab.fetch_button.grid_info()
        check("remote tab: Fetch model info is beside the API/admin URL entry",
              int(grid.get("row", -1)) == 0 and int(grid.get("column", -1)) == 2, grid)
        tab.vars["base_url"].set(base + "/models")
        tab.vars["api_key"].set(KEY)
        tab.vars["model"].set("")
        tab.fetch_models()
        info = tab.model_info_text.get()
        detail = tab.action_text.get()
        check("remote tab: full /v1/models link reads both models",
              tab.vars["base_url"].get() == base and tuple(tab.model_box.cget("values")) == tuple(IDS),
              (tab.vars["base_url"].get(), tab.model_box.cget("values")))
        check("remote tab: first model is selected for an empty field", tab.vars["model"].get() == IDS[0], tab.vars["model"].get())
        check("remote tab: model ids and both context windows are shown",
              all(x in info for x in IDS) and "1,048,576" in info and "131,072" in info, info)
        check("remote tab: success message names the API base", "已从 %s 读取模型信息" % base in detail, detail)
        tab.vars["model"].set(IDS[1])
        tab.fetch_models()
        check("remote tab: chosen existing model is kept on refresh",
              tab.vars["model"].get() == IDS[1], tab.vars["model"].get())
        tab.vars["base_url"].set(base + "/admin/fleet")
        tab.fetch_models()
        check("remote tab: a management link reads the normal /models list",
              tab.vars["base_url"].get() == base and tuple(tab.model_box.cget("values")) == tuple(IDS)
              and tab.vars["model"].get() == IDS[1], (tab.vars["base_url"].get(), tab.vars["model"].get()))

        tab.vars["api_key"].set("wrong-key")
        tab.vars["model"].set("keep-me")
        tab.fetch_models()
        detail = tab.action_text.get()
        check("remote tab: a wrong key is explained and does not overwrite Model ID",
              "API Key" in detail and tab.vars["model"].get() == "keep-me", (detail, tab.vars["model"].get()))

        tab.vars["api_key"].set(KEY)
        tab.vars["base_url"].set("http://127.0.0.1:%d/empty" % port)
        tab.fetch_models()
        detail = tab.action_text.get()
        check("remote tab: an empty models list is reported",
              "没有返回任何模型" in detail and tab.vars["model"].get() == "keep-me", detail)

        tab.vars["model"].set("")
        tab.vars["base_url"].set("http://127.0.0.1:%d/only-admin/admin/fleet" % port)
        tab.fetch_models()
        info = tab.model_info_text.get()
        detail = tab.action_text.get()
        check("remote tab: admin/fleet fallback lists models when /v1/models is absent",
              tab.vars["base_url"].get() == "http://127.0.0.1:%d/only-admin/v1" % port
              and tuple(tab.model_box.cget("values")) == ("admin-only-model",)
              and tab.vars["model"].get() == "admin-only-model", (tab.vars["base_url"].get(), tab.model_box.cget("values"), tab.vars["model"].get()))
        check("remote tab: the admin fallback shows the returned model and context",
              "admin-only-model" in info and "65,536" in info and detail.startswith("已从 "), (info, detail))

        tab.vars["base_url"].set("ftp://127.0.0.1/models")
        tab.fetch_models()
        check("remote tab: a non-HTTP link is refused with a message",
              "读取模型信息失败" in tab.action_text.get(), tab.action_text.get())
    finally:
        if tab is not None:
            tab.shutdown()
            tab.destroy()
        root.destroy()
        server.shutdown()
        server.server_close()

if failures:
    print("%d check(s) failed: %s" % (len(failures), failures))
    raise SystemExit(1)
print("all checks passed")
