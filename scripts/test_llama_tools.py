"""Checks for gui\\llama_tools.py and the modules under it: the JSONC and TOML editing, the
OpenCode and Codex entries, and the three tabs of the window.

    python -I -B -X utf8 scripts\\test_llama_tools.py
    python -I -B -X utf8 scripts\\test_llama_tools.py --shots OUT_FOLDER --shot-script SHOT_PS1
    python -I -B -X utf8 scripts\\test_llama_tools.py --start-server 128K 默认 --stop-external

Writes only into a temporary folder; the real OpenCode and Codex files are not touched.  The
window needs a display.  The live checks talk to a llama-server that is already running, when
there is one; only --start-server stops and starts servers (see live_cycle at the bottom).
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import tomllib
import urllib.request

# Never let the test window poll or seed from the operator's real remote profile or project config.
os.environ["PYAGENTDECK_REMOTE_CONFIG"] = os.path.join(
    tempfile.gettempdir(), "pyagentdeck-test-remote-no-profile-%d.json" % os.getpid())
os.environ["PYAGENTDECK_CONFIG"] = os.path.join(
    tempfile.gettempdir(), "pyagentdeck-test-no-project-config-%d.json" % os.getpid())
os.environ["PYAGENTDECK_LANGUAGE"] = "zh_CN"

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "gui"))

import jsonc  # noqa: E402
import toml_edit  # noqa: E402
import llama_tools as app  # noqa: E402
from client_configs import (  # noqa: E402
    CODEX_DEFAULTS, OPENCODE_DEFAULTS, ConfigError, codex_default_path, codex_profile, normalize_base,
    opencode_default_path, read_codex, read_opencode, remove_codex, remove_opencode, write_codex,
    write_opencode,
)

failures = []


def check(name, condition, detail=""):
    print("%s %s%s" % ("ok  " if condition else "FAIL", name, "" if condition else "  -> " + str(detail)[:400]))
    if not condition:
        failures.append(name)


def catch(fn):
    """The exception fn raises, or its result when it does not."""
    try:
        return fn()
    except Exception as err:  # noqa: BLE001 - the test wants the exception object
        return err


def plain(text):
    return json.loads(jsonc.jsonc_to_json(text))


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)


def pump(window, seconds):
    """Processes the window's events for a while, as mainloop would."""
    end = time.time() + seconds
    while time.time() < end:
        window.update()
        time.sleep(0.05)


class Boxes:
    """Stands in for the message boxes, which no test may wait for."""

    def __init__(self, yes=False):
        self.yes, self.asked, self.errors, self.infos = yes, [], [], []

    def askyesno(self, title, message, **_):
        self.asked.append(message)
        return self.yes

    def showerror(self, title, message, **_):
        self.errors.append(str(message))

    def showinfo(self, title, message, **_):
        self.infos.append(str(message))


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def shot(script, target, window):
    """A picture of the window.  The window has to keep handling its messages while PowerShell
    takes it, so PowerShell runs in the background and the events are pumped until it is done."""
    capture = subprocess.Popen(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script,
                                "-ProcessId", str(os.getpid()), "-Out", target])
    end = time.time() + 40
    while capture.poll() is None and time.time() < end:
        window.update()
        time.sleep(0.05)
    if capture.poll() is None:
        capture.kill()
        raise RuntimeError("the screenshot did not finish: " + target)
    print("screenshot %s -> exit %d" % (target, capture.returncode))


# ---------------------------------------------------------------- starting a server through the tab

def option(args, name, default=None):
    return args[args.index(name) + 1] if name in args and args.index(name) + 1 < len(args) else default


def live_cycle(args):
    """Stops a server that is running (with --stop-external), starts one through the tab, checks it, stops it.
    With --abandon the process ends while the server runs, to see that the job object ends it too."""
    preset = option(args, "--start-server")
    app.messagebox = Boxes(yes=True)
    tool = app.Tool()
    tool.geometry("+40+20")
    tab = tool.server
    pump(tool, 5)
    print("before: %s | %s" % (tab.s["status"].get(), tab.s["detail"].get()))
    if "--stop-external" in args and tab.health:
        stopped = tab.stop(ask=False)
        pump(tool, 3)
        check("live: stops a server started another way", stopped and app.probe(9931) is None
              and tab.s["status"].get() == "未运行", (stopped, tab.s["status"].get()))
    tab.s["preset"].set(preset)
    tab.apply_preset()
    tab.s["verbose"].set("--verbose" in args)
    started = time.time()
    tab.start()
    pump(tool, 2)
    check("live: start", tab.alive() and tab.s["status"].get().startswith("启动中"), (tab.alive(), tab.s["status"].get()))
    while tab.s["status"].get() != "运行中" and tab.alive() and time.time() - started < 150:
        pump(tool, 0.5)
    detail = tab.s["detail"].get()
    check("live: running", tab.s["status"].get() == "运行中" and "上下文窗口 %s" % format(app.PRESETS[preset]["ctx"], ",") in detail
          and "进程内存" in detail, (tab.s["status"].get(), detail))
    print("running after %.1f s: %s" % (time.time() - started, detail))
    log = tab.log_view.get("1.0", "end-1c")
    print("log lines: %d" % log.count("\n"))
    for line in log.splitlines():
        if any(word in line for word in ("MiB", "n_ctx", "server is listening", "main:")):
            print("   " + line[:200])
    if "--shot-script" in args:
        pump(tool, 3)
        target = option(args, "--shot-out", os.path.join(tempfile.gettempdir(), "server_tab.png"))
        shot(option(args, "--shot-script"), target, tool)
        print("screenshot: " + target)
    if "--abandon" in args:
        print("leaving the server (pid %d) behind on purpose" % tab.proc.pid)
        os._exit(0)
    if "--hold" in args:
        pump(tool, float(option(args, "--hold", "10")))
    tab.stop()
    pump(tool, 3)
    check("live: stop", not tab.alive() and tab.s["status"].get().startswith("已退出") and app.probe(tab.port) is None,
          (tab.alive(), tab.s["status"].get()))
    check("live: the log holds the exit", "服务已退出" in tab.log_view.get("1.0", "end"), tab.log_view.get("1.0", "end-20c"))
    print("after stop: %s" % tab.s["status"].get())
    tool.server.shutdown()
    tool.remote.shutdown()
    tool.destroy()
    return failures


def screenshots(args):
    """A picture of each tab."""
    app.messagebox = Boxes()
    tool = app.Tool()
    tool.geometry("+40+20")
    book = tool.book
    pump(tool, 5)
    for widget, name in ((tool.server, "server"), (tool.opencode, "opencode"), (tool.codex, "codex")):
        book.select(widget)
        pump(tool, 1.5)
        target = os.path.join(option(args, "--shots"), "tab_%s.png" % name)
        shot(option(args, "--shot-script"), target, tool)
        print(target)
    tool.server.shutdown()
    tool.remote.shutdown()
    tool.destroy()
    return []


if __name__ == "__main__" and ("--start-server" in sys.argv[1:] or "--shots" in sys.argv[1:]):
    # the two driver modes open the window and do not run the tests
    mode = sys.argv[1:]
    left = live_cycle(mode) if "--start-server" in mode else screenshots(mode)
    print("\n%s" % ("%d check(s) failed: %s" % (len(left), left) if left else "all checks passed"))
    sys.exit(1 if left else 0)


# ---------------------------------------------------------------- reading JSONC

sample = """// top comment
{
  /* block
     comment */
  "a": 1, // trailing
  "url": "http://x//y/*z*/",
  "list": [1, 2, 3,],
  "o": {"x": true, "y": null,},
}"""
check("jsonc_to_json", plain(sample) == {"a": 1, "url": "http://x//y/*z*/", "list": [1, 2, 3], "o": {"x": True, "y": None}})
check("trailing text after the root is reported", isinstance(catch(lambda: jsonc._Parser(sample + " x").parse()), jsonc.JsoncError))
check("an unterminated object is reported", isinstance(catch(lambda: jsonc._Parser('{"a": ').parse()), jsonc.JsoncError))

# ---------------------------------------------------------------- editing JSONC in place

def expect(name, start, actions, wanted, keep=()):
    """Runs the ("set", path, value) / ("delete", path) actions on start; the result must parse as wanted."""
    doc = jsonc.Doc(start)
    for action in actions:
        if action[0] == "set":
            doc.set(action[1], action[2])
        else:
            doc.delete(action[1])
    check(name + ": value", plain(doc.text) == wanted, "%s\n--- got ---\n%s" % (wanted, doc.text))
    check(name + ": keeps text", all(part in doc.text for part in keep), doc.text)
    return doc.text


ENTRY = {"name": "llama.cpp (local)", "package": "@opencode/ai/providers/openai-compatible",
         "settings": {"baseURL": "http://127.0.0.1:9931/v1"}, "models": {"m": {"name": "M"}}}

pretty = '''{
  "$schema": "https://opencode.ai/config.json",
  // my comment
  "theme": "dark",
  "keybinds": {"a": 1}
}'''
got = expect("insert into pretty file", pretty, [("set", ("providers", "llamacpp"), ENTRY)],
             {"$schema": "https://opencode.ai/config.json", "theme": "dark", "keybinds": {"a": 1},
              "providers": {"llamacpp": ENTRY}},
             keep=['// my comment', '"theme": "dark"', '"keybinds": {"a": 1}'])
check("insert into pretty file: layout", got == pretty[:-2] + ''',
  "providers": {
    "llamacpp": {
      "name": "llama.cpp (local)",
      "package": "@opencode/ai/providers/openai-compatible",
      "settings": {
        "baseURL": "http://127.0.0.1:9931/v1"
      },
      "models": {
        "m": {
          "name": "M"
        }
      }
    }
  }
}
''', got)

expect("insert into file with trailing commas", '{\n  "a": 1, // one\n  "b": [1,],\n}', [("set", ("c",), 3)],
       {"a": 1, "b": [1], "c": 3}, keep=['"a": 1, // one', '"b": [1,]'])
text = expect("insert into one-line object", '{ "a": 1 }', [("set", ("b",), {"x": [1]}), ("set", ("b", "y"), 2)],
              {"a": 1, "b": {"x": [1], "y": 2}})
check("one-line object keeps its style", text.startswith('{ "a": 1,\n  "b": {') and text.rstrip().endswith('} }'), text)
expect("insert into empty object", "{}", [("set", ("a",), 1), ("set", ("b",), 2)], {"a": 1, "b": 2})
expect("insert into empty multi-line object", "{\n}", [("set", ("a",), 1), ("set", ("b",), 2)], {"a": 1, "b": 2})
expect("create on empty text", "", [("set", ("a", "b", "c"), 1)], {"a": {"b": {"c": 1}}})
expect("replace a scalar by an object", '{"a": 1}', [("set", ("a", "b"), 2)], {"a": {"b": 2}})
expect("replace inside a nested object", '{"a": {"b": 1}}', [("set", ("a", "b"), {"c": 2})], {"a": {"b": {"c": 2}}})
expect("replace an existing provider", '{"providers": {"p": {"x": 1}}, "other": true}',
       [("set", ("providers", "p"), {"y": 2})], {"providers": {"p": {"y": 2}}, "other": True}, keep=['"other": true'])
crlf = jsonc.Doc("{\r\n  \"a\": 1\r\n}")
crlf.set(("b",), 2)
check("CRLF file keeps CRLF", crlf.text == "{\r\n  \"a\": 1,\r\n  \"b\": 2\r\n}\r\n", repr(crlf.text))

expect("delete the only member", '{"a": 1}', [("delete", ("a",))], {})
expect("delete the first member", '{\n  "a": 1,\n  "b": 2\n}', [("delete", ("a",))], {"b": 2})
expect("delete the last member", '{\n  "a": 1,\n  "b": 2\n}', [("delete", ("b",))], {"a": 1})
expect("delete the last member that has a comma", '{\n  "a": 1,\n  "b": 2,\n}', [("delete", ("b",))], {"a": 1})
expect("delete the first of three", '{"a": 1, "b": 2, "c": 3}', [("delete", ("a",))], {"b": 2, "c": 3})
expect("delete the middle of three", '{"a": 1, "b": 2, "c": 3}', [("delete", ("b",))], {"a": 1, "c": 3})
expect("delete a nested member", '{"a": {"b": 1, "c": 2}}', [("delete", ("a", "b"))], {"a": {"c": 2}})
text = expect("delete keeps the comment before the neighbour", '{\n  // about a\n  "a": 1,\n  "b": 2\n}',
              [("delete", ("b",))], {"a": 1}, keep=["// about a"])
check("delete keeps the comment before the neighbour: exact text", text == '{\n  // about a\n  "a": 1\n}\n', repr(text))
text = expect("delete takes the comment that belonged to it", '{\n  "a": 1,\n  // about b\n  "b": 2\n}',
              [("delete", ("b",))], {"a": 1})
check("delete takes the comment that belonged to it: exact text", text == '{\n  "a": 1\n}\n', repr(text))
text = expect("delete a member that is alone on its line", '{\n  "a": 1,\n  "b": 2\n}', [("delete", ("a",))], {"b": 2})
check("delete a member that is alone on its line: its line goes too", text == '{\n  "b": 2\n}\n', repr(text))
text = expect("delete the only member, on its own line", '{\n  "a": 1\n}', [("delete", ("a",))], {})
check("delete the only member, on its own line: no empty line left", text == "{\n}\n", repr(text))
text = expect("delete a member next to others on one line", '{"a": 1, "b": 2, "c": 3}', [("delete", ("b",))], {"a": 1, "c": 3})
check("delete a member next to others on one line: exact text", text == '{"a": 1, "c": 3}\n', repr(text))
text = expect("delete keeps a comment that shared the line", '{\n  "a": 1, // one\n  "b": 2\n}', [("delete", ("a",))], {"b": 2})
check("delete keeps a comment that shared the line: text", text == '{\n  // one\n  "b": 2\n}\n', repr(text))
doc = jsonc.Doc('{"a": 1}')
check("deleting what is not there changes nothing", doc.delete(("z",)) is False and doc.text == '{"a": 1}')

folder = tempfile.mkdtemp(prefix="qwen4-tools-")
only_comments = os.path.join(folder, "comments.jsonc")
write(only_comments, "// reserved for later\n")
doc = jsonc.Doc.load(only_comments)
doc.set(("a",), 1)
check("comments-only file keeps its comments", doc.text == '// reserved for later\n{\n  "a": 1\n}\n', repr(doc.text))

# ---------------------------------------------------------------- editing TOML in place

def tables(text):
    return [r["name"] for r in toml_edit._scan(text) if r["kind"] == "table"]


toml_sample = '''# Codex config
model = "gpt-5"          # the default
approval_policy = "on-request"

[model_providers.openai]
name = "OpenAI"
base_url = "https://api.openai.com/v1"

[profiles.foo]
model = "o3"
trust = [ "a", "b" ]
note = """
[model_providers.x]
looks like a header, but it is inside a string"""
'''
check("toml: scan finds the tables, not the look-alike in a string",
      tables(toml_sample) == ["model_providers.openai", "profiles.foo"], tables(toml_sample))
doc = toml_edit.TomlDoc(toml_sample)
doc.set_key("model", "qwen4-35b-a3b")
line = doc.text.splitlines()[1]
check("toml: setting a key keeps its comment", line.startswith('model = "qwen4-35b-a3b"') and line.endswith("# the default"), line)
doc.set_key("model_provider", "llamacpp")
check("toml: a new top-level key goes behind the last one, before the first table",
      doc.text.index('approval_policy') < doc.text.index('model_provider = "llamacpp"') < doc.text.index("[model_providers.openai]"), doc.text)
doc.set_table("model_providers.llamacpp", {"name": "llama.cpp", "base_url": "http://127.0.0.1:9931/v1"})
data = tomllib.loads(doc.text)
check("toml: new table", data["model_providers"]["llamacpp"] == {"name": "llama.cpp", "base_url": "http://127.0.0.1:9931/v1"}, data)
check("toml: the rest parses to the same as before",
      data["profiles"]["foo"] == {"model": "o3", "trust": ["a", "b"], "note": "[model_providers.x]\nlooks like a header, but it is inside a string"}
      and data["approval_policy"] == "on-request", data)
doc.set_table("model_providers.openai", {"name": "OpenAI 2"})
check("toml: setting one key of a table keeps the others",
      tomllib.loads(doc.text)["model_providers"]["openai"] == {"name": "OpenAI 2", "base_url": "https://api.openai.com/v1"}, doc.text)
doc.set_table("model_providers.llamacpp", {"base_url": "http://127.0.0.1:9932/v1", "wire_api": "responses"})
check("toml: a key added to a table lands in that table",
      tomllib.loads(doc.text)["model_providers"]["llamacpp"] == {"name": "llama.cpp", "base_url": "http://127.0.0.1:9932/v1", "wire_api": "responses"}, doc.text)
check("toml: delete_table", doc.delete_table("model_providers.openai") and
      set(tomllib.loads(doc.text)["model_providers"]) == {"llamacpp"} and "OpenAI 2" not in doc.text, doc.text)
check("toml: deleting a table keeps the others", tables(doc.text) == ["profiles.foo", "model_providers.llamacpp"], doc.text)
check("toml: delete_key", doc.delete_key("approval_policy") and "approval_policy" not in tomllib.loads(doc.text), doc.text)
check("toml: deleting what is not there", doc.delete_key("zzz") is False and doc.delete_table("zzz") is False)
last = toml_edit.TomlDoc("a = 1\n\n[t]\nb = 2\n")
last.delete_table("t")
check("toml: deleting the last table leaves no blank line at the end", last.text == "a = 1\n", repr(last.text))
parent = toml_edit.TomlDoc("[a.b]\nx = 1\n[c]\ny = 2\n")
parent.delete_table("a.b")
check("toml: deleting the only child removes the parent header", parent.text == "[c]\ny = 2\n", repr(parent.text))
middle = toml_edit.TomlDoc("[a]\nx = 1\n\n[b]\ny = 2\n\n[c]\nz = 3\n")
middle.delete_table("b")
check("toml: deleting the table in the middle keeps its neighbours", middle.text == "[a]\nx = 1\n\n[c]\nz = 3\n", repr(middle.text))
crlf = toml_edit.TomlDoc("a = 1\r\n[b]\r\nc = 2\r\n")
crlf.set_key("d", 4)
check("toml: CRLF file keeps CRLF", crlf.text == "a = 1\r\nd = 4\r\n[b]\r\nc = 2\r\n", repr(crlf.text))
check("toml: a missing file is an empty document", toml_edit.TomlDoc.load(os.path.join(folder, "no.toml")).text == "")
broken = os.path.join(folder, "broken.toml")
write(broken, "a = = 1\n")
check("toml: a broken file is reported", isinstance(catch(lambda: toml_edit.TomlDoc.load(broken)), toml_edit.TomlError))
check("toml: values are written the TOML way",
      toml_edit.toml_value(True) == "true" and toml_edit.toml_value("a \"b\"") == '"a \\"b\\""'
      and toml_edit.toml_value(["a", 2]) == '["a", 2]', toml_edit.toml_value("a \"b\""))

# ---------------------------------------------------------------- the OpenCode entries

cfg = dict(OPENCODE_DEFAULTS)
path = os.path.join(folder, "sub", "opencode.jsonc")
write_opencode(path, cfg)
text = read(path)
data = plain(text)
check("new file: providers", data["providers"]["llamacpp"] == {
    "name": "Qwen4 35B A3B (local llama.cpp)", "package": "@opencode/ai/providers/openai-compatible",
    "settings": {"baseURL": "http://127.0.0.1:9931/v1"},
    "models": {"qwen4-35b-a3b": {
        "name": "Qwen4 35B A3B (local llama.cpp)",
        "capabilities": {"tools": True, "input": ["text", "image"], "output": ["text"]},
        "limit": {"context": 1048576, "output": 8192},
        "body": {"chat_template_kwargs": {"enable_thinking": False}}}}}, data)
check("new file: default model", data["model"] == "llamacpp/qwen4-35b-a3b", data.get("model"))
check("new file: ends with a newline, LF", text.endswith("}\n") and "\r" not in text, repr(text[-20:]))
check("new file: read back", read_opencode(path) == cfg, read_opencode(path))

cfg2 = dict(cfg, context=524288, no_think=False, default=False, base="http://127.0.0.1:9931")
write_opencode(path, cfg2)
data = plain(read(path))
model = data["providers"]["llamacpp"]["models"]["qwen4-35b-a3b"]
check("update: values", model["limit"]["context"] == 524288 and "body" not in model, model)
check("update: address without /v1 gets /v1", data["providers"]["llamacpp"]["settings"]["baseURL"] == "http://127.0.0.1:9931/v1")
check("update: default model line goes when it pointed here", "model" not in data, data)
check("update: read back", read_opencode(path) == dict(cfg2, base="http://127.0.0.1:9931/v1"), read_opencode(path))
check("update: backup holds the previous version", '"context": 1048576' in read(path + ".bak"))
check("update: no temp file left", not os.path.exists(path + ".tmp"))

other = os.path.join(folder, "opencode.jsonc")
original = '''{
  "$schema": "https://opencode.ai/config.json",
  // keep me
  "theme": "dark",
  "model": "openai/gpt-5",
  "providers": {
    "mine": {
      "name": "Mine",
      "package": "@opencode/ai/providers/openai-compatible",
      "settings": { "baseURL": "http://127.0.0.1:9931/v1", },
      "models": { "other-model": { "name": "Other" }, "qwen4-35b-a3b": { "name": "Old" } }
    }
  },
  "keybinds": { "a": 1 },
}
'''
write(other, original)
write_opencode(other, dict(cfg, provider="mine", default=False))
after = read(other)
data = plain(after)
check("existing file: comments and other keys untouched",
      '// keep me\n  "theme": "dark",\n  "model": "openai/gpt-5",' in after and '"keybinds": { "a": 1 },' in after, after)
head = original[:original.index('"mine": {')]
tail = original[original.index('  },\n  "keybinds"'):]
check("existing file: everything outside the provider is byte for byte the same",
      after.startswith(head) and after.endswith(tail) and "Old" not in after, after)
check("existing file: the other model stays", data["providers"]["mine"]["models"]["other-model"] == {"name": "Other"}, data)
check("existing file: provider name kept", data["providers"]["mine"]["name"] == "Mine", data)
check("existing file: read back finds the local provider", read_opencode(other)["provider"] == "mine", read_opencode(other))
check("existing file: backup equals the original", read(other + ".bak") == original)

write_opencode(other, dict(cfg, provider="mine", default=True))
check("existing file: default model line points here when asked", plain(read(other))["model"] == "mine/qwen4-35b-a3b")

two = os.path.join(folder, "two.jsonc")
write(two, json.dumps({"model": "second/m", "providers": {
    "first": {"settings": {"baseURL": "http://127.0.0.1:9931/v1"}, "models": {"m": {"limit": {"context": 1000}}}},
    "second": {"settings": {"baseURL": "http://127.0.0.1:9932/v1"}, "models": {"m": {"limit": {"context": 2000}}}},
    "remote": {"settings": {"baseURL": "https://example.com/v1"}, "models": {"m": {}}}}}))
found = read_opencode(two)
check("several local providers: the one the default model names is read",
      found["provider"] == "second" and found["context"] == 2000 and found["default"] is True, found)

check("remove: our model is there and goes", remove_opencode(other, "mine", "qwen4-35b-a3b") is True)
data = plain(read(other))
check("remove: what is left", data == {
    "$schema": "https://opencode.ai/config.json", "theme": "dark",
    "providers": {"mine": {"name": "Mine", "package": "@opencode/ai/providers/openai-compatible",
                           "settings": {"baseURL": "http://127.0.0.1:9931/v1"},
                           "models": {"other-model": {"name": "Other"}}}},
    "keybinds": {"a": 1}}, data)
check("remove: the rest of the file is still there", '// keep me' in read(other) and '"keybinds": { "a": 1 },' in read(other), read(other))
check("remove: second time says there was nothing", remove_opencode(other, "mine", "qwen4-35b-a3b") is False)

small = os.path.join(folder, "small.jsonc")
write(small, '{"model": "llamacpp/qwen4-35b-a3b", "providers": {"llamacpp": {"models": {"qwen4-35b-a3b": {}}}}}\n')
remove_opencode(small, "llamacpp", "qwen4-35b-a3b")
check("remove: empty providers block and model line go too", plain(read(small)) == {}, read(small))

# An OpenCode v2 model object (with a reasoning variant) must stay a valid default
# through read/write/remove; removing its provider must not leave a dangling model object.
reasoning_value = {
    "$schema": "https://opencode.ai/config.json",
    "model": {"providerID": "radiance", "model": "qwen4-35b-a3b", "variant": "low"},
    "providers": {"radiance": {
        "name": "9700x2 Radiance (Qwen4 35B A3B)",
        "package": "@opencode/ai/providers/openai-compatible",
        "settings": {"baseURL": "http://192.168.30.228:8000/v1", "apiKey": "test-secret"},
        "models": {"qwen4-35b-a3b": {
            "name": "9700x2 Radiance (Qwen4 35B A3B)",
            "capabilities": {"tools": True, "input": ["text", "image"], "output": ["text"],
                             "reasoning": {"supported": True, "effort": ["none", "low", "high", "xhigh"]}},
            "settings": {"reasoningEffort": "low"},
            "limit": {"context": 1048576, "output": 8192},
            "variants": [{"id": "none", "settings": {"reasoningEffort": "none"}},
                         {"id": "low", "settings": {"reasoningEffort": "low"}},
                         {"id": "high", "settings": {"reasoningEffort": "high"}}],
        }},
    }},
}
reasoning_path = os.path.join(folder, "reasoning.jsonc")
write(reasoning_path, json.dumps(reasoning_value, ensure_ascii=False, indent=2))
reasoning_found = read_opencode(reasoning_path)
check("object default: read recognizes model object and active variant",
      reasoning_found["provider"] == "radiance" and reasoning_found["model"] == "qwen4-35b-a3b"
      and reasoning_found["default"] is True and reasoning_found["no_think"] is False, reasoning_found)
write_opencode(reasoning_path, dict(reasoning_found, name="9700x2 Radiance (Qwen4 35B A3B)"))
data = plain(read(reasoning_path))
model = data["providers"]["radiance"]["models"]["qwen4-35b-a3b"]
check("object default: write preserves variant, reasoning capability, settings and variants",
      data["model"] == {"providerID": "radiance", "model": "qwen4-35b-a3b", "variant": "low"}
      and model["capabilities"]["reasoning"]["effort"] == ["none", "low", "high", "xhigh"]
      and model["settings"]["reasoningEffort"] == "low"
      and [item["id"] for item in model["variants"]] == ["none", "low", "high"], data)

write_opencode(reasoning_path, dict(reasoning_found, no_think=True))
data = plain(read(reasoning_path))
model = data["providers"]["radiance"]["models"]["qwen4-35b-a3b"]
check("reasoning model: disable thinking uses the none variant, not conflicting enable_thinking",
      data["model"]["variant"] == "none" and model["settings"]["reasoningEffort"] == "none"
      and "body" not in model and model["capabilities"]["reasoning"]["supported"] is True, data)
check("reasoning model: reading no-think state and default object still works",
      read_opencode(reasoning_path)["no_think"] is True and read_opencode(reasoning_path)["default"] is True,
      read_opencode(reasoning_path))
write_opencode(reasoning_path, dict(reasoning_found, no_think=False))
data = plain(read(reasoning_path))
model = data["providers"]["radiance"]["models"]["qwen4-35b-a3b"]
check("reasoning model: enabling thinking returns to the low variant",
      data["model"]["variant"] == "low" and model["settings"]["reasoningEffort"] == "low"
      and "body" not in model, data)

write_opencode(reasoning_path, dict(reasoning_found, default=False))
check("object default: clearing default removes the whole model object",
      "model" not in plain(read(reasoning_path)) and read_opencode(reasoning_path)["default"] is False,
      plain(read(reasoning_path)))

remove_value = os.path.join(folder, "reasoning-remove.jsonc")
write(remove_value, json.dumps(reasoning_value, ensure_ascii=False, indent=2))
check("object default: remove removes the default model object referencing the provider",
      remove_opencode(remove_value, "radiance", "qwen4-35b-a3b") is True
      and plain(read(remove_value)) == {"$schema": "https://opencode.ai/config.json"}
      and read_opencode(remove_value) is None, read(remove_value))

# Muse-Glimmer has vision/video input and low/medium/high/xhigh reasoning, with no
# supported "none" variant. Saving must keep those capabilities and refuse an
# impossible disable-thinking request without rewrites.
muse_value = json.loads(json.dumps(reasoning_value))
muse_model = muse_value["providers"]["radiance"]["models"]["qwen4-35b-a3b"]
muse_model["capabilities"].update({
    "input": ["text", "image", "video"],
    "reasoning": {"supported": True, "effort": ["low", "medium", "high", "xhigh"]},
})
muse_model["settings"] = {"reasoningEffort": "medium"}
muse_model["variants"] = [{"id": name, "settings": {"reasoningEffort": name}}
                          for name in ("low", "medium", "high", "xhigh")]
muse_value["model"]["variant"] = "medium"
muse_path = os.path.join(folder, "muse-glimmer.jsonc")
write(muse_path, json.dumps(muse_value, ensure_ascii=False, indent=2))
muse_found = read_opencode(muse_path)
write_opencode(muse_path, dict(muse_found, name="Muse-Glimmer 1.5 30B"))
muse_before = read(muse_path)
muse_after = plain(muse_before)["providers"]["radiance"]["models"]["qwen4-35b-a3b"]
check("Muse-like model: save preserves video input, reasoning effort and variants",
      muse_after["capabilities"]["input"] == ["text", "image", "video"]
      and muse_after["capabilities"]["reasoning"]["effort"] == ["low", "medium", "high", "xhigh"]
      and muse_after["settings"]["reasoningEffort"] == "medium"
      and [item["id"] for item in muse_after["variants"]] == ["low", "medium", "high", "xhigh"]
      and plain(muse_before)["model"]["variant"] == "medium", muse_after)
rejected = catch(lambda: write_opencode(muse_path, dict(muse_found, no_think=True)))
check("Muse-like model: unsupported disable-thinking is refused without touching the file",
      isinstance(rejected, ConfigError) and "不支持关闭思考" in str(rejected)
      and read(muse_path) == muse_before, (type(rejected).__name__, str(rejected), read(muse_path) == muse_before))

check("address: adds /v1", normalize_base("http://127.0.0.1:9931") == "http://127.0.0.1:9931/v1")
check("address: keeps a longer path", normalize_base("http://host:8080/api/v1/") == "http://host:8080/api/v1")
check("address: rejects junk", isinstance(catch(lambda: normalize_base("localhost:9931")), ConfigError))
bad = os.path.join(folder, "bad.jsonc")
write(bad, '{"a": 1,,}')
check("a broken file is reported and left alone",
      isinstance(catch(lambda: write_opencode(bad, cfg)), jsonc.JsoncError) and read(bad) == '{"a": 1,,}', catch(lambda: write_opencode(bad, cfg)))
array = os.path.join(folder, "array.jsonc")
write(array, "[1, 2]")
check("a file that is not an object is reported", isinstance(catch(lambda: read_opencode(array)), jsonc.JsoncError))

# ---------------------------------------------------------------- the Codex entries

cpath = os.path.join(folder, "codex", "qwen4-local.config.toml")
write_codex(cpath, dict(CODEX_DEFAULTS))
text = read(cpath)
check("codex: profile file layout", text == (
    'model = "qwen4-35b-a3b"\nmodel_provider = "llamacpp"\nmodel_context_window = 1048576\n'
    'model_auto_compact_token_limit = 800000\nweb_search = "disabled"\n\n[model_providers.llamacpp]\n'
    'name = "llama.cpp (Qwen4 local)"\nbase_url = "http://127.0.0.1:9931/v1"\n'), repr(text))
check("codex: read back", read_codex(cpath) == {k: v for k, v in CODEX_DEFAULTS.items() if k != "profile"}, read_codex(cpath))
cfg = dict(CODEX_DEFAULTS, context=262144, compact=200000, base="http://127.0.0.1:9931", name="Local")
write_codex(cpath, cfg)
check("codex: update", read_codex(cpath) == dict({k: v for k, v in cfg.items() if k != "profile"}, base="http://127.0.0.1:9931/v1"), read_codex(cpath))
check("codex: update keeps the layout", read(cpath) == (
    'model = "qwen4-35b-a3b"\nmodel_provider = "llamacpp"\nmodel_context_window = 262144\n'
    'model_auto_compact_token_limit = 200000\nweb_search = "disabled"\n\n[model_providers.llamacpp]\nname = "Local"\nbase_url = "http://127.0.0.1:9931/v1"\n'), repr(read(cpath)))
check("codex: backup holds the previous version", "model_context_window = 1048576" in read(cpath + ".bak"))
check("codex: profile name", codex_profile(cpath) == "qwen4-local" and codex_profile(os.path.join(folder, "config.toml")) == "")

conf = os.path.join(folder, "codex", "config.toml")
original_toml = '''# my Codex setup
approval_policy = "on-request"     # ask me
model = "gpt-5"
model_provider = "openai"
model_reasoning_effort = "high"

[model_providers.openai]
name = "OpenAI"
base_url = "https://api.openai.com/v1"

[tui]
theme = "dark"
'''
write(conf, original_toml)
write_codex(conf, dict(CODEX_DEFAULTS))
after = read(conf)
data = tomllib.loads(after)
check("codex: existing config.toml gets the provider and the model keys",
      data["model_providers"]["llamacpp"] == {"name": "llama.cpp (Qwen4 local)", "base_url": "http://127.0.0.1:9931/v1"}
      and data["model"] == "qwen4-35b-a3b" and data["model_provider"] == "llamacpp" and data["model_context_window"] == 1048576, data)
check("codex: the rest of config.toml is byte for byte the same",
      after.startswith('# my Codex setup\napproval_policy = "on-request"     # ask me\nmodel = "qwen4-35b-a3b"\nmodel_provider = "llamacpp"\n')
      and '[model_providers.openai]\nname = "OpenAI"\nbase_url = "https://api.openai.com/v1"\n\n[tui]\ntheme = "dark"\n' in after, after)
check("codex: read back from config.toml", read_codex(conf)["provider"] == "llamacpp" and read_codex(conf)["model"] == "qwen4-35b-a3b", read_codex(conf))
check("codex: remove from config.toml", remove_codex(conf, "llamacpp") is True)
after = read(conf)
check("codex: config.toml keeps its other content and the file",
      tomllib.loads(after) == {"approval_policy": "on-request", "model_reasoning_effort": "high",
                               "model_providers": {"openai": {"name": "OpenAI", "base_url": "https://api.openai.com/v1"}},
                               "tui": {"theme": "dark"}} and os.path.exists(conf), after)
check("codex: removing again says there was nothing", remove_codex(conf, "llamacpp") is False)

check("codex: remove deletes the emptied profile file", remove_codex(cpath, "llamacpp") is True and not os.path.exists(cpath), os.listdir(os.path.dirname(cpath)))
check("codex: removing from the deleted profile is harmless", remove_codex(cpath, "llamacpp") is False)
for name, change in (("compact above context", dict(compact=1048576)), ("not a number", dict(context="big")),
                     ("slash in the provider", dict(provider="a/b")), ("empty model", dict(model=""))):
    fresh = os.path.join(folder, "never-written", "x.toml")
    err = catch(lambda: write_codex(fresh, dict(CODEX_DEFAULTS, **change)))
    check("codex: refuses %s" % name, isinstance(err, ConfigError) and not os.path.exists(fresh), err)

# ---------------------------------------------------------------- the window: the llama.cpp tab

answers = Boxes(yes=True)
app.messagebox = answers
tool = app.Tool()
tool.withdraw()
book = tool.book
check("window: four tabs", [book.tab(tab_id, "text") for tab_id in book.tabs()] ==
      ["llama.cpp 服务", "远程服务", "OpenCode", "Codex"])

tab = tool.server
builds = app.available_builds()
build = tab.s["build"].get()
if builds:
    check("server tab: the default Qwen4-compatible build is chosen", build == "b13368" and build in builds, build)
    check("server tab: Qwen4 is the default model and only its presets are listed",
          tab.s["model"].get() == app.MODEL_QWEN4
          and tab.model_box.get() == app.tr(app.MODELS[app.MODEL_QWEN4]["label"])
          and list(tab.preset_box.cget("values")) == [app.tr(n) for n in app.MODELS[app.MODEL_QWEN4]["presets"]] + [app.tr(app.CUSTOM)],
          (tab.s["model"].get(), tab.model_box.get(), tab.preset_box.cget("values")))
    check("server tab: starts on the local 128K single-GPU preset",
          tab.s["preset"].get() == "128K 单卡（本机）" and tab.s["gpu"].get() == app.PRESETS["128K 单卡（本机）"]["gpu"],
          (tab.s["preset"].get(), tab.s["gpu"].get()))
    check("server tab: default local command",
          tab.s["command"].get() == 'serve.cmd -Build %s -Ctx 131072 -Port 9931 -KvType q8_0 -ExtraArgs "--batch-size 2048 --ubatch-size 512"' % build,
          tab.s["command"].get())
    tab.s["preset"].set("1M 推荐")
    tab.apply_preset()
    check("server tab: command for upstream 1M preset", tab.s["command"].get() == (
        'serve.cmd -Build %s -Ctx 1048576 -Port 9931 -KvType q8_0 -NoMtp -ExtraArgs "--n-cpu-moe 18 --batch-size 1024 --ubatch-size 1024"' % build),
        tab.s["command"].get())
    check("server tab: upstream 1M preset has MTP off", tab.s["mtp"].get() is False and tab.s["cpu_moe"].get() == "18")
    for name, wanted in (
            ("512K 推荐", 'serve.cmd -Build %s -Ctx 524288 -Port 9931 -KvType q8_0 -ExtraArgs "--n-cpu-moe 8 --batch-size 2048 --ubatch-size 2048"'),
            ("256K 推荐", "serve.cmd -Build %s -Ctx 262144 -Port 9931 -KvType f16"),
            ("128K 默认", "serve.cmd -Build %s -Ctx 131072 -Port 9931 -KvType f16")):
        tab.s["preset"].set(name)
        tab.apply_preset()
        check("server tab: preset %s fills the fields" % name,
              tab.s["command"].get() == wanted % build and tab.s["mtp"].get() is True and tab.s["gpu"].get() == app.PRESETS[name]["gpu"],
              (tab.s["command"].get(), tab.s["gpu"].get()))
    tab.s["ctx"].set("393216")
    check("server tab: own values show as custom", tab.s["preset"].get() == "自定义" and tab.s["gpu"].get().startswith("自定义"), tab.s["gpu"].get())
    tab.s["ctx"].set("131072")
    check("server tab: back on a known preset", tab.s["preset"].get() == "128K 默认", tab.s["preset"].get())
    tab.s["verbose"].set(True)
    check("server tab: the verbose flag shows in the command", tab.s["command"].get().endswith(" -LogVerbose"), tab.s["command"].get())
    tab.s["verbose"].set(False)
    tab.s["ctx"].set("abc")
    check("server tab: an incomplete number is named", tab.s["command"].get().startswith("（") and "整数" in tab.s["command"].get(), tab.s["command"].get())
    tab.s["ctx"].set("131072")
    tab.s["ubatch"].set("8192")
    check("server tab: ubatch above batch is refused", "ubatch" in tab.s["command"].get(), tab.s["command"].get())
    tab.s["ubatch"].set("2048")
    tab.s["port"].set("abc")
    check("server tab: a bad port stops the checks", tab.port == 0 and "端口" in tab.s["command"].get(), tab.s["command"].get())
    tab.s["port"].set("9931")
    check("server tab: the port is picked up", tab.port == 9931)
    settings = tab.settings()
    check("server tab: settings", settings == dict(build=build, ctx=131072, port=9931, kv="f16", mtp=True, cpu_moe=0,
                                                  batch=4096, ubatch=2048, verbose=False), settings)
    exe, args = app.resolve_command(app.serve_arguments(settings))
    check("server tab: the command comes from serve.ps1",
          exe.endswith("\\llama-cuda\\%s\\llama-server.exe" % build) and os.path.exists(exe), exe)
    check("server tab: the context reaches the server command", args[args.index("--ctx-size") + 1] == "131072", args)
    check("server tab: MTP on means the draft flags", "--spec-type" in args and "draft-mtp" in args, args)
    exe, args = app.resolve_command(app.serve_arguments(dict(settings, kv="q8_0", mtp=False, cpu_moe=18, batch=1024, ubatch=1024, verbose=True)))
    check("server tab: KV type, no MTP, CPU layers and batch go through (the server takes the last value it is given)",
          args.count("q8_0") == 4 and "--spec-type" not in args and args[args.index("--n-cpu-moe") + 1] == "18"
          and ["--batch-size", "1024"] in (args[i:i + 2] for i in range(len(args)))
          and ["--ubatch-size", "1024"] in (args[i:i + 2] for i in range(len(args))) and "-v" in args, args)
    err = catch(lambda: app.resolve_command(["-Build", "nope"]))
    check("server tab: a missing build is reported", isinstance(err, ConfigError) and "Missing" in str(err), err)
else:
    print("skip local llama.cpp checks: no llama-cuda build in this checkout")
    check("server tab: missing local binaries do not stop the window",
          tab.s["command"].get().startswith("（") and "llama-server.exe" in tab.s["command"].get(), tab.s["command"].get())
    check("window: remote-only setup opens on the Remote tab",
          book.nametowidget(book.select()) == tool.remote, book.select())

check("server tab: lines of the server's output are understood", [app.log_line_of(raw) for raw in (
    b"0.00.159.723 I srv  llama_server: initializing ...\r\n", b"tick 1\rtick 2\r\n", b"plain\n", b"\r\n",
    b"load 50%\rload 100%\n", b"\xe4\xb8\xad\xe6\x96\x87 ok\r\n")] == [
    "0.00.159.723 I srv  llama_server: initializing ...", "tick 2", "plain", "", "load 100%", "中文 ok"],
    [app.log_line_of(raw) for raw in (b"a\r\n", b"t1\rt2\r\n")])

tab.log_line("info load_tensors: n_layer = 41")
tab.log_line("common_init_dRAFT: W server does not support some feature")
tab.log_line("CUDA error: out of memory")
last = int(tab.log_view.index("end-1c").split(".")[0]) - 1
tagged = {tab.log_view.get("%d.0" % n, "%d.end" % n).strip(): tab.log_view.tag_names("%d.0" % n) for n in range(last - 2, last + 1)}
check("server tab: error and warning lines are marked",
      "err" in tagged["CUDA error: out of memory"] and "warn" in tagged["common_init_dRAFT: W server does not support some feature"]
      and tagged["info load_tensors: n_layer = 41"] == (), tagged)
for n in range(4500):
    tab.log_line("filler %d" % n)
lines = int(tab.log_view.index("end-1c").split(".")[0]) - 1
check("server tab: the log is cut, oldest lines first", 3000 <= lines <= 4000 and tab.log_view.get("1.0", "1.end").startswith("filler "), (lines, tab.log_view.get("1.0", "1.end")))
tab.clear_log()
check("server tab: clear log", tab.log_view.index("end-1c").split(".")[0] == "1")

tab.refresh(None, None, None)
check("server tab: nothing there", tab.s["status"].get() == "未运行" and str(tab.lamp.itemcget("lamp", "fill")) == app.GREY, tab.s["status"].get())
tab.exit_code = 3
tab.refresh()
check("server tab: exit code is shown", tab.s["status"].get() == "已退出（代码 3）", tab.s["status"].get())
tab.exit_code = None
tab.refresh({"ms": 12, "model": "qwen4-35b-a3b", "ctx": 1048576}, None, 50 * 2 ** 30)
check("server tab: a server started elsewhere", tab.s["status"].get() == "运行中（不是本工具启动的）"
      and "模型 qwen4-35b-a3b" in tab.s["detail"].get() and "上下文窗口 1,048,576" in tab.s["detail"].get()
      and "响应 12 ms" in tab.s["detail"].get() and "系统可用内存 50.0 GB" in tab.s["detail"].get(), tab.s["detail"].get())
tab.events.put(("log", "line through the queue"))
tab.events.put(("health", None, None, None))
tab.drain()
check("server tab: events from the threads reach the window", tab.log_view.get("1.0", "end-1c") == "line through the queue\n"
      and tab.s["status"].get() == "未运行", (tab.log_view.get("1.0", "end-1c"), tab.s["status"].get()))

check("memory: this process", (app.process_memory(os.getpid()) or 0) > 2 ** 20, app.process_memory(os.getpid()))
check("memory: the system", (app.system_available() or 0) > 2 ** 28, app.system_available())
port = free_port()
check("probe: nothing on a free port", app.probe(port) is None)
check("port_owner: nothing on a free port", app.port_owner(port) is None)
listener = socket.socket()
listener.bind(("127.0.0.1", port))
listener.listen(1)
owner = app.port_owner(port)
listener.close()
check("port_owner: finds who listens", owner == (os.getpid(), "python"), owner)
live = app.probe(9931)
if live:
    check("live: probe reads the running server", live.get("model") == "qwen4-35b-a3b" and live.get("ctx") == 1048576 and live["ms"] > 0, live)
    check("live: port_owner names llama-server", app.port_owner(9931)[1] == "llama-server", app.port_owner(9931))
    tab.refresh(live, None, None)
    check("live: the tab shows the running server", tab.s["status"].get() == "运行中（不是本工具启动的）", tab.s["status"].get())
else:
    print("skip live checks: nothing answers on 127.0.0.1:9931")

# ---------------------------------------------------------------- the window: the OpenCode tab

oc_tab = tool.opencode
check("opencode tab: default path", oc_tab.path.get() == opencode_default_path(), oc_tab.path.get())
window_path = os.path.join(folder, "gui", "opencode.jsonc")
oc_tab.path.set(window_path)
oc_tab.load()
check("opencode tab: starts with the defaults", oc_tab.vars["base"].get() == OPENCODE_DEFAULTS["base"] and oc_tab.vars["default"].get() is True)
check("opencode tab: says the file is new", "还没有此服务" in oc_tab.status.get(), oc_tab.status.get())
check("opencode tab: the new file is announced below", "还不存在" in oc_tab.file_view.get("1.0", "end"), oc_tab.file_view.get("1.0", "end"))

oc_tab.vars["context"].set("262144")
oc_tab.vars["no_think"].set(False)
oc_tab.save()
data = plain(read(window_path))
written = data["providers"]["llamacpp"]["models"]["qwen4-35b-a3b"]
check("opencode tab: save writes what the form says", written["limit"]["context"] == 262144 and "body" not in written, written)
check("opencode tab: save reports it", "已写入 providers.llamacpp" in oc_tab.status.get(), oc_tab.status.get())
check("opencode tab: the file is shown below", '"baseURL": "http://127.0.0.1:9931/v1"' in oc_tab.file_view.get("1.0", "end"))

oc_tab.vars["context"].set("abc")
oc_tab.save()
check("opencode tab: a bad number is refused with a message", answers.errors and "整数" in answers.errors[-1], answers.errors)
oc_tab.vars["context"].set("1048576")
oc_tab.vars["base"].set("127.0.0.1:9931")
oc_tab.save()
check("opencode tab: a bad address is refused", answers.errors and "http://" in answers.errors[-1], answers.errors)
oc_tab.vars["base"].set("http://127.0.0.1:9931")
oc_tab.save()
check("opencode tab: the address is completed to /v1", oc_tab.vars["base"].get() == "http://127.0.0.1:9931/v1", oc_tab.vars["base"].get())

answers.asked.clear()
oc_tab.remove()
check("opencode tab: remove asks first", answers.asked and "providers.llamacpp" in answers.asked[0], answers.asked)
check("opencode tab: remove empties the new file", plain(read(window_path)) == {} and read(window_path) == "{\n}\n", read(window_path))
check("opencode tab: remove reports it", "已移除 providers.llamacpp" in oc_tab.status.get(), oc_tab.status.get())

oc_tab.vars["base"].set("http://127.0.0.1:9")
oc_tab.test()
check("opencode tab: a dead address is reported in the window", oc_tab.conn.get().startswith("连不上"), oc_tab.conn.get())
if live:
    oc_tab.vars["base"].set("http://127.0.0.1:9931")
    oc_tab.fetch()
    check("live: opencode tab fetch reads model and context from the server",
          oc_tab.vars["model"].get() == "qwen4-35b-a3b" and oc_tab.vars["context"].get() == "1048576"
          and oc_tab.conn.get().startswith("已读取") and oc_tab.vars["base"].get().endswith("/v1"),
          (oc_tab.vars["model"].get(), oc_tab.vars["context"].get(), oc_tab.conn.get(), oc_tab.vars["base"].get()))
    oc_tab.test()
    check("live: opencode tab test reports the model", oc_tab.conn.get() == "服务在线，模型：qwen4-35b-a3b", oc_tab.conn.get())

# ---------------------------------------------------------------- the window: the Codex tab

cx_tab = tool.codex
check("codex tab: default path", cx_tab.path.get() == codex_default_path(), cx_tab.path.get())
check("codex tab: hint names the profile", "--profile qwen4-local" in cx_tab.hint.get(), cx_tab.hint.get())
cfile = os.path.join(folder, "gui", "qwen4-local.config.toml")
cx_tab.path.set(cfile)
cx_tab.load()
check("codex tab: starts with the defaults", cx_tab.vars["base"].get() == CODEX_DEFAULTS["base"] and cx_tab.vars["compact"].get() == "800000")
check("codex tab: says the file is new", "还没有此服务" in cx_tab.status.get(), cx_tab.status.get())

cx_tab.vars["context"].set("262144")
cx_tab.save()
check("codex tab: the threshold has to stay below the context", answers.errors and "阈值小于上下文窗口" in answers.errors[-1], answers.errors)
cx_tab.vars["compact"].set("200000")
cx_tab.save()
saved = tomllib.loads(read(cfile))
check("codex tab: save writes what the form says",
      saved["model_context_window"] == 262144 and saved["model_auto_compact_token_limit"] == 200000
      and saved["model_providers"]["llamacpp"]["base_url"] == "http://127.0.0.1:9931/v1", saved)
check("codex tab: save reports it", "已写入 [model_providers.llamacpp]" in cx_tab.status.get(), cx_tab.status.get())
check("codex tab: the file is shown below", 'base_url = "http://127.0.0.1:9931/v1"' in cx_tab.file_view.get("1.0", "end"))

cx_tab.vars["compact"].set("abc")
cx_tab.save()
check("codex tab: a bad number is refused with a message", answers.errors and "整数" in answers.errors[-1], answers.errors)

if live:
    cx_tab.fetch()
    check("live: codex tab fetch sets context and threshold",
          cx_tab.vars["context"].get() == "1048576" and cx_tab.vars["compact"].get() == "838860", (cx_tab.vars["context"].get(), cx_tab.vars["compact"].get()))

answers.asked.clear()
cx_tab.remove()
check("codex tab: remove asks first", answers.asked and "model_providers.llamacpp" in answers.asked[0], answers.asked)
check("codex tab: remove deletes the profile file", not os.path.exists(cfile), os.listdir(os.path.dirname(cfile)))
check("codex tab: remove reports it", "已移除 model_providers.llamacpp" in cx_tab.status.get(), cx_tab.status.get())

global_file = os.path.join(folder, "gui", "config.toml")
cx_tab.path.set(global_file)
check("codex tab: config.toml gets the global hint", "全局配置" in cx_tab.hint.get() and "--profile" not in cx_tab.hint.get(), cx_tab.hint.get())
cx_tab.load()
cx_tab.save()
cx_tab.remove()
check("codex tab: config.toml stays after removing the entries", os.path.exists(global_file) and tomllib.loads(read(global_file)) == {}, read(global_file))

check("window: closing without a server of its own", tool.server.shutdown() and tool.server.closing.is_set()
      and tool.remote.shutdown() and tool.remote.closing.is_set())
tool.destroy()

shutil.rmtree(folder, ignore_errors=True)


if __name__ == "__main__":
    print("\n%s" % ("%d check(s) failed: %s" % (len(failures), failures) if failures else "all checks passed"))
    sys.exit(1 if failures else 0)
