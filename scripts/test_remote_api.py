"""Checks for remote OpenAI-compatible servers that require a Bearer API key.

    python -I -B -X utf8 scripts\\test_remote_api.py

Uses a throwaway local HTTP server and temporary config files only.
"""
import json
import os
import sys
import tempfile
import threading
import tomllib
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

os.environ["PYAGENTDECK_LANGUAGE"] = "zh_CN"

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "gui"))

import jsonc  # noqa: E402
import llama_tools as app  # noqa: E402
from client_configs import (  # noqa: E402
    CODEX_DEFAULTS, OPENCODE_DEFAULTS, OPENCODE_PACKAGE, query_service, read_codex, read_opencode,
    remove_codex, write_codex, write_opencode,
)

failures = []
KEY = "test-only-secret"


def check(name, condition, detail=""):
    print("%s %s%s" % ("ok  " if condition else "FAIL", name, "" if condition else "  -> " + str(detail)[:500]))
    if not condition:
        failures.append(name)


def catch(fn):
    try:
        return fn()
    except Exception as err:  # noqa: BLE001 - the test needs the exception object
        return err


class ModelsHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/v1/models":
            self.send_response(404)
            self.end_headers()
            return
        if self.headers.get("Authorization") != "Bearer " + KEY:
            body = b'{"error":"unauthorized"}'
            self.send_response(401)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        body = json.dumps({"object": "list", "data": [{
            "id": "qwen4-35b-a3b", "object": "model", "owned_by": "radiance", "max_model_len": 1048576,
        }]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


server = ThreadingHTTPServer(("127.0.0.1", 0), ModelsHandler)
threading.Thread(target=server.serve_forever, daemon=True).start()
base = "http://127.0.0.1:%d/v1" % server.server_address[1]
try:
    unauthorized = catch(lambda: query_service(base, api_key="wrong"))
    check("query: missing/wrong key is a 401", isinstance(unauthorized, urllib.error.HTTPError)
          and unauthorized.code == 401, unauthorized)
    check("query: a 401 is explained as an API Key problem", "API Key" in app.why(unauthorized), app.why(unauthorized))
    ids, windows = query_service(base, api_key=KEY)
    check("query: bearer key reaches /models", ids == ["qwen4-35b-a3b"], ids)
    check("query: Radiance max_model_len is the context window", windows == {"qwen4-35b-a3b": 1048576}, windows)
finally:
    server.shutdown()
    server.server_close()

with tempfile.TemporaryDirectory() as folder:
    oc_path = os.path.join(folder, "opencode.jsonc")
    cfg = dict(OPENCODE_DEFAULTS, base="http://192.168.30.228:8000", api_key=KEY,
               name="9700x2 Qwen4 35B A3B", context=1048576, output=8192)
    write_opencode(oc_path, cfg)
    data = json.loads(jsonc.jsonc_to_json(open(oc_path, encoding="utf-8").read()))
    provider = data["providers"]["llamacpp"]
    check("opencode: remote base and API key are written",
          provider["settings"] == {"baseURL": "http://192.168.30.228:8000/v1", "apiKey": KEY},
          provider.get("settings"))
    check("opencode: new provider uses the chosen display name",
          provider["name"] == cfg["name"] and provider["models"]["qwen4-35b-a3b"]["name"] == cfg["name"], provider.get("name"))
    check("opencode: package and model remain explicit",
          provider["package"] == OPENCODE_PACKAGE and data["model"] == "llamacpp/qwen4-35b-a3b", data.get("model"))
    found = read_opencode(oc_path)
    check("opencode: remote non-local provider is read back",
          found == dict(cfg, base="http://192.168.30.228:8000/v1"), found)

    root = app.tk.Tk()
    root.withdraw()
    try:
        tab = app.OpenCodeTab(root)
        tab.path.set(oc_path)
        tab.load()
        shown = tab.file_view.get("1.0", "end")
        check("opencode tab: remote values and hidden key are loaded",
              tab.vars["base"].get() == "http://192.168.30.228:8000/v1"
              and tab.vars["api_key"].get() == KEY and KEY not in shown and "•" * 24 in shown,
              (tab.vars["base"].get(), tab.vars["api_key"].get(), shown))
        tab.destroy()
    finally:
        root.destroy()

    write_opencode(oc_path, dict(cfg, api_key=""))
    data = json.loads(jsonc.jsonc_to_json(open(oc_path, encoding="utf-8").read()))
    check("opencode: clearing the key removes apiKey", "apiKey" not in data["providers"]["llamacpp"]["settings"], data)
    check("opencode: a keyless remote provider reads back", read_opencode(oc_path)["api_key"] == "", read_opencode(oc_path))

    picks = os.path.join(folder, "pick.jsonc")
    with open(picks, "w", encoding="utf-8") as fh:
        json.dump({"model": "remote/m", "providers": {
            "local": {"settings": {"baseURL": "http://127.0.0.1:9931/v1"},
                      "models": {"m": {"limit": {"context": 1000}}}},
            "remote": {"package": OPENCODE_PACKAGE, "settings": {"baseURL": "https://llm.example/v1"},
                       "models": {"m": {"limit": {"context": 2000}}}},
        }}, fh)
    picked = read_opencode(picks)
    check("opencode: the default model may name a remote provider",
          picked["provider"] == "remote" and picked["context"] == 2000 and picked["default"] is True, picked)

    cx_path = os.path.join(folder, "qwen4-local.config.toml")
    ccfg = dict(CODEX_DEFAULTS, base="http://192.168.30.228:8000", api_key=KEY,
                name="9700x2 Radiance (Qwen4 35B A3B)", context=1048576, compact=838860)
    write_codex(cx_path, ccfg)
    with open(cx_path, "rb") as fh:
        saved = tomllib.load(fh)
    check("codex: bearer token and web_search setting are written",
          saved["model_providers"]["llamacpp"]["experimental_bearer_token"] == KEY
          and saved["model_providers"]["llamacpp"]["base_url"] == "http://192.168.30.228:8000/v1"
          and saved["web_search"] == "disabled", saved)
    found = read_codex(cx_path)
    check("codex: remote provider and token are read back",
          found == dict({k: v for k, v in ccfg.items() if k != "profile"}, base="http://192.168.30.228:8000/v1"), found)

    write_codex(cx_path, dict(ccfg, api_key=""))
    with open(cx_path, "rb") as fh:
        saved = tomllib.load(fh)
    check("codex: clearing the key removes the bearer token",
          "experimental_bearer_token" not in saved["model_providers"]["llamacpp"] and read_codex(cx_path)["api_key"] == "", saved)
    check("codex: remove deletes the profile and its generated setting",
          remove_codex(cx_path, "llamacpp") is True and not os.path.exists(cx_path), os.listdir(folder))

    orphan = os.path.join(folder, "orphan.config.toml")
    with open(orphan, "w", encoding="utf-8") as fh:
        fh.write('model = "qwen4-35b-a3b"\nmodel_provider = "llamacpp"\n'
                 'model_context_window = 1048576\nmodel_auto_compact_token_limit = 800000\n'
                 'web_search = "disabled"\n')
    check("codex: top-level keys still go when the provider table is already missing",
          remove_codex(orphan, "llamacpp") is True and not os.path.exists(orphan), os.listdir(folder))

print("\n%s" % ("%d check(s) failed: %s" % (len(failures), failures) if failures else "all checks passed"))
sys.exit(1 if failures else 0)
