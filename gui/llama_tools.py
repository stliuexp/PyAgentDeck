"""Tkinter app for the local Qwen4 setup, in three tabs.

  * llama.cpp 服务: start the server with the settings serve.ps1 takes (context length, KV
    precision, MTP, ...), watch whether it answers, and read its log;
  * OpenCode: write, update or remove the server in OpenCode's opencode.jsonc;
  * Codex: the same for Codex's config files.

    python gui\\llama_tools.py          or double-click llama_tools.cmd

The server tab runs exactly what serve.cmd would run: it asks serve.ps1 for the command
(-PrintCommand) and starts that itself, so that it holds the process and gets its output.
"""
import ctypes
import json
import os
import queue
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

sys.dont_write_bytecode = True  # leaves no __pycache__ folder next to the program
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # noqa: E402 - the modules next to this file

from client_configs import (  # noqa: E402
    CODEX_DEFAULTS, OPENCODE_DEFAULTS, ConfigError, check_ids, codex_default_path, codex_profile,
    normalize_base, opencode_default_path, query_service, read_codex, read_opencode, remove_codex,
    remove_opencode, write_codex, write_opencode,
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GREY, GREEN, AMBER, RED = "#888", "#080", "#c80", "#c00"
KEEP = object()  # "keep the last value" for ServerTab.refresh

# ---------------------------------------------------------------- llama.cpp settings

# what TUTORIAL.md 3.3 measured; gpu is what the server holds in GPU memory and what is left
PRESETS = {
    "1M 推荐": dict(ctx=1048576, kv="q8_0", mtp=False, cpu_moe=18, batch=1024, ubatch=1024,
                   gpu="28.6 GiB，余约 4.8 GiB"),
    "512K 推荐": dict(ctx=524288, kv="q8_0", mtp=True, cpu_moe=8, batch=2048, ubatch=2048,
                     gpu="28.6 GiB，余约 4.8 GiB"),
    "256K 推荐": dict(ctx=262144, kv="f16", mtp=True, cpu_moe=0, batch=4096, ubatch=2048,
                     gpu="约 30.4 GiB，余约 3 GiB"),
    "128K 默认": dict(ctx=131072, kv="f16", mtp=True, cpu_moe=0, batch=4096, ubatch=2048,
                     gpu="26.1 GiB，余约 6.5 GiB"),
}
CUSTOM = "自定义"
KV_TYPES = ("f16", "q8_0", "q4_0")

def available_builds():
    """The folders under llama-cuda that hold a llama-server.exe, newest name first."""
    folder = os.path.join(ROOT, "llama-cuda")
    try:
        return sorted((name for name in os.listdir(folder)
                       if os.path.exists(os.path.join(folder, name, "llama-server.exe"))), reverse=True)
    except OSError:
        return []

def serve_arguments(s):
    """The arguments serve.cmd takes for the settings s."""
    args = ["-Build", s["build"], "-Ctx", str(s["ctx"]), "-Port", str(s["port"]), "-KvType", s["kv"]]
    if not s["mtp"]:
        args.append("-NoMtp")
    extra = ["--n-cpu-moe", str(s["cpu_moe"])] if s["cpu_moe"] else []
    if (s["batch"], s["ubatch"]) != (4096, 2048):
        extra += ["--batch-size", str(s["batch"]), "--ubatch-size", str(s["ubatch"])]
    if extra:
        args += ["-ExtraArgs", " ".join(extra)]
    if s["verbose"]:
        args.append("-LogVerbose")
    return args

def command_line(args):
    """serve.cmd followed by the arguments, quoted the way they have to be typed."""
    return "serve.cmd " + " ".join('"%s"' % a if " " in a else a for a in args)

def resolve_command(args):
    """(executable, arguments) that serve.ps1 would run, from its -PrintCommand output."""
    try:
        out = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", os.path.join(ROOT, "serve.ps1"),
             *args, "-PrintCommand"], capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as err:
        raise ConfigError("无法运行 serve.ps1：%s" % err)
    lines = out.stdout.decode("utf-8", "replace").strip().splitlines()
    if out.returncode != 0 or not lines:
        first = next((line.strip() for line in out.stderr.decode("utf-8", "replace").splitlines() if line.strip()), "")
        raise ConfigError(first or "serve.ps1 没有给出要运行的命令")
    command = json.loads(lines[-1])
    return command["exe"], [str(arg) for arg in command["args"]]

def probe(port, timeout=1.5):
    """None when no llama-server answers on the port, else its round-trip time and what /v1/models says."""
    base = "http://127.0.0.1:%d" % port
    started = time.perf_counter()
    info = {}
    try:
        with urllib.request.urlopen(base + "/health", timeout=timeout) as resp:
            if json.loads(resp.read().decode("utf-8")).get("status") != "ok":
                return None
        info["ms"] = (time.perf_counter() - started) * 1000
        with urllib.request.urlopen(base + "/v1/models", timeout=timeout) as resp:
            model = json.loads(resp.read().decode("utf-8"))["data"][0]
        info["model"] = model.get("id")
        info["ctx"] = (model.get("meta") or {}).get("n_ctx")
    except (OSError, ValueError, KeyError, IndexError):
        return info if "ms" in info else None
    return info

def port_owner(port):
    """(pid, process name) of the program that listens on the port, or None."""
    script = ("$c = Get-NetTCPConnection -LocalPort %d -State Listen -ErrorAction SilentlyContinue | "
              "Select-Object -First 1; if ($c) { $p = Get-Process -Id $c.OwningProcess -ErrorAction SilentlyContinue; "
              "'{0} {1}' -f $c.OwningProcess, $p.ProcessName }" % port)
    try:
        out = subprocess.run(["powershell.exe", "-NoProfile", "-Command", script], capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    words = out.stdout.decode("utf-8", "replace").split()
    return (int(words[0]), words[1]) if len(words) >= 2 and words[0].isdigit() else None

def _windows_memory():
    """(function pid -> private bytes of a process, function -> free system memory) on Windows."""
    if sys.platform != "win32":
        return None, None
    import ctypes.wintypes as wt

    class Counters(ctypes.Structure):
        _fields_ = [("cb", wt.DWORD), ("PageFaultCount", wt.DWORD)] + [
            (name, ctypes.c_size_t) for name in (
                "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage", "QuotaPagedPoolUsage",
                "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage",
                "PrivateUsage")]

    class Status(ctypes.Structure):
        _fields_ = [("dwLength", wt.DWORD), ("dwMemoryLoad", wt.DWORD)] + [
            (name, ctypes.c_ulonglong) for name in (
                "ullTotalPhys", "ullAvailPhys", "ullTotalPageFile", "ullAvailPageFile", "ullTotalVirtual",
                "ullAvailVirtual", "ullAvailExtendedVirtual")]

    kernel32 = ctypes.windll.kernel32
    kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    kernel32.OpenProcess.restype = wt.HANDLE
    kernel32.CloseHandle.argtypes = [wt.HANDLE]
    ctypes.windll.psapi.GetProcessMemoryInfo.argtypes = [wt.HANDLE, wt.LPVOID, wt.DWORD]
    kernel32.GlobalMemoryStatusEx.argtypes = [wt.LPVOID]

    def private(pid):
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return None
        counters = Counters()
        counters.cb = ctypes.sizeof(counters)
        try:
            if not ctypes.windll.psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
                return None
            return counters.PrivateUsage
        finally:
            kernel32.CloseHandle(handle)

    def available():
        status = Status()
        status.dwLength = ctypes.sizeof(status)
        return status.ullAvailPhys if kernel32.GlobalMemoryStatusEx(ctypes.byref(status)) else None

    return private, available

def _kill_with_parent(proc):
    """A job object that ends the process when this program ends, even when its window is killed."""
    if sys.platform != "win32":
        return None
    import ctypes.wintypes as wt

    class Basic(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
                    ("LimitFlags", wt.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wt.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wt.DWORD), ("SchedulingClass", wt.DWORD)]

    class Extended(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", Basic)] + [
            (name, ctypes.c_ulonglong) for name in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount", "ReadTransferCount",
                "WriteTransferCount", "OtherTransferCount")] + [
            (name, ctypes.c_size_t) for name in (
                "ProcessMemoryLimit", "JobMemoryLimit", "PeakProcessMemoryUsed", "PeakJobMemoryUsed")]

    kernel32 = ctypes.windll.kernel32
    kernel32.CreateJobObjectW.argtypes = [wt.LPVOID, wt.LPCWSTR]
    kernel32.CreateJobObjectW.restype = wt.HANDLE
    kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    kernel32.OpenProcess.restype = wt.HANDLE
    kernel32.SetInformationJobObject.argtypes = [wt.HANDLE, ctypes.c_int, wt.LPVOID, wt.DWORD]
    kernel32.AssignProcessToJobObject.argtypes = [wt.HANDLE, wt.HANDLE]
    kernel32.CloseHandle.argtypes = [wt.HANDLE]
    job = kernel32.CreateJobObjectW(None, None)
    limits = Extended()
    limits.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not job or not kernel32.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
        return None
    handle = kernel32.OpenProcess(0x0100 | 0x0001, False, proc.pid)  # SET_QUOTA | TERMINATE
    if handle:
        kernel32.AssignProcessToJobObject(job, handle)
        kernel32.CloseHandle(handle)
    return job  # the handle stays open until this program ends; closing it is what stops the server

process_memory, system_available = _windows_memory()

def gib(value):
    return "%.1f GB" % (value / 2 ** 30) if value else "—"

def elapsed(seconds):
    h, rest = divmod(int(max(seconds, 0)), 3600)
    m, s = divmod(rest, 60)
    return "%d:%02d:%02d" % (h, m, s) if h else "%d:%02d" % (m, s)

def why(err):
    """A failed connection in one line."""
    code = getattr(err, "code", None)
    if code in (401, 403):
        return "HTTP %s（API Key 不正确或缺失）" % code
    if code:
        return "HTTP %s（地址要以 /v1 结尾）" % code
    return str(getattr(err, "reason", None) or err)

def watched(stop, work, period):
    """Runs work every period seconds in its own thread until stop is set."""
    while not stop.is_set():
        work()
        stop.wait(period)


def log_line_of(raw):
    """One piece of the server's output as the line to show.  Lines end in \\r\\n on Windows, and
    a progress line holds several \\r-separated states, of which the last one counts."""
    return raw.decode("utf-8", "replace").rstrip("\r\n").rsplit("\r", 1)[-1]

# ---------------------------------------------------------------- the config tabs

class ConfigTab(ttk.Frame):
    """A tab around one config file: the file on top, the service it points at, the form, the file text."""
    DEFAULTS = {}
    NUMBERS = (("context", "上下文窗口"))
    DONE = "已写入"
    HINT = ""
    GLOBAL_HINT = ""
    EXT = ".txt"
    FILETYPES = [("所有文件", "*.*")]

    def __init__(self, master, path):
        super().__init__(master, padding=12)
        self.path = tk.StringVar(value=path)
        self.conn = tk.StringVar(value="")
        self.status = tk.StringVar(value="")
        self.hint = tk.StringVar(value="")
        self.vars = {"base": tk.StringVar(value=self.DEFAULTS["base"]),
                     "api_key": tk.StringVar(value=self.DEFAULTS.get("api_key", ""))}
        self.columnconfigure(0, weight=1)
        self.rowconfigure(4, weight=1)

        top = ttk.Frame(self)
        top.grid(row=0, column=0, sticky="ew")
        top.columnconfigure(1, weight=1)
        ttk.Label(top, text="配置文件").grid(row=0, column=0, sticky="w")
        ttk.Entry(top, textvariable=self.path).grid(row=0, column=1, sticky="ew", padx=8)
        ttk.Button(top, text="浏览…", command=self.browse).grid(row=0, column=2)
        ttk.Button(top, text="重新载入", command=self.load).grid(row=0, column=3, padx=(8, 0))
        ttk.Label(self, textvariable=self.hint, foreground="#555", justify="left", wraplength=880).grid(
            row=1, column=0, sticky="w", pady=(6, 0))

        service = ttk.LabelFrame(self, text="推理服务（OpenAI 兼容）", padding=10)
        service.grid(row=2, column=0, sticky="ew", pady=(10, 8))
        service.columnconfigure(1, weight=1)
        ttk.Label(service, text="API 地址").grid(row=0, column=0, sticky="w", pady=3)
        ttk.Entry(service, textvariable=self.vars["base"]).grid(row=0, column=1, sticky="ew", padx=8)
        ttk.Button(service, text="测试连接", command=self.test).grid(row=0, column=2)
        ttk.Button(service, text="从服务读取", command=self.fetch).grid(row=0, column=3, padx=(8, 0))
        ttk.Label(service, text="API Key").grid(row=1, column=0, sticky="w", pady=3)
        ttk.Entry(service, textvariable=self.vars["api_key"], show="•").grid(row=1, column=1, sticky="ew", padx=8)
        ttk.Label(service, text="留空表示服务不需要认证", foreground="#555").grid(row=1, column=2, columnspan=2, sticky="w")
        ttk.Label(service, textvariable=self.conn, foreground="#555").grid(row=2, column=1, columnspan=3, sticky="w")

        self.form = ttk.LabelFrame(self, text="写进文件的内容", padding=10)
        self.form.grid(row=3, column=0, sticky="ew")
        self.form.columnconfigure(1, weight=3)
        self.form.columnconfigure(3, weight=2)
        self.build_form()

        files = ttk.LabelFrame(self, text="文件内容", padding=6)
        files.grid(row=4, column=0, sticky="nsew", pady=(8, 0))
        files.columnconfigure(0, weight=1)
        files.rowconfigure(0, weight=1)
        self.file_view = tk.Text(files, wrap="none", font=("Consolas", 10), height=10, state="disabled")
        ysb = ttk.Scrollbar(files, orient="vertical", command=self.file_view.yview)
        xsb = ttk.Scrollbar(files, orient="horizontal", command=self.file_view.xview)
        self.file_view.configure(yscrollcommand=ysb.set, xscrollcommand=xsb.set)
        self.file_view.grid(row=0, column=0, sticky="nsew")
        ysb.grid(row=0, column=1, sticky="ns")
        xsb.grid(row=1, column=0, sticky="ew")

        self.path.trace_add("write", lambda *_: self.show_text())
        self.load()

    # -- building the form

    def entry(self, row, column, label, key, value, span=1):
        if label:
            ttk.Label(self.form, text=label).grid(row=row, column=column - 1, sticky="w", pady=3)
        var = self.vars.get(key) or tk.StringVar(value=value)
        self.vars[key] = var
        ttk.Entry(self.form, textvariable=var).grid(row=row, column=column, columnspan=span, sticky="ew", padx=8)

    def check(self, row, column, text, key, value):
        var = self.vars.get(key) or tk.BooleanVar(value=value)
        self.vars[key] = var
        ttk.Checkbutton(self.form, text=text, variable=var).grid(
            row=row, column=column, columnspan=2, sticky="w", pady=(8, 0))

    def actions(self, row):
        ttk.Button(self.form, text="写入 / 更新配置", command=self.save).grid(row=row, column=0, columnspan=2, sticky="w", pady=(12, 4))
        ttk.Button(self.form, text="从配置中移除", command=self.remove).grid(row=row, column=2, columnspan=2, sticky="w", pady=(12, 4))
        self.status_label = ttk.Label(self.form, textvariable=self.status)
        self.status_label.grid(row=row + 1, column=0, columnspan=5, sticky="w")

    # -- helpers

    def file(self):
        # a path dropped onto a launcher sometimes arrives with its quotes
        return os.path.expanduser(self.path.get().strip().strip('"'))

    def say(self, message, error=False):
        self.status.set(message)
        self.status_label.configure(foreground=RED if error else GREEN)

    def hint_text(self, path):
        return self.HINT

    def show_text(self):
        path = self.file()
        self.hint.set(self.hint_text(path))
        try:
            with open(path, encoding="utf-8-sig") as fh:
                shown = fh.read()
        except OSError:
            shown = "（文件还不存在。点“写入 / 更新配置”会创建它。）"
        secret = self.vars["api_key"].get().strip()
        if secret:
            shown = shown.replace(secret, "•" * 24)
        self.file_view.configure(state="normal")
        self.file_view.delete("1.0", "end")
        self.file_view.insert("1.0", shown)
        self.file_view.configure(state="disabled")

    def collect(self):
        provider, model = self.vars["provider"].get().strip(), self.vars["model"].get().strip()
        check_ids(provider, model)
        cfg = {"provider": provider, "model": model, "name": self.vars["name"].get().strip() or model}
        for key, label in self.NUMBERS:
            try:
                cfg[key] = int(self.vars[key].get().strip())
            except ValueError:
                raise ConfigError("%s要填整数" % label)
            if cfg[key] <= 0:
                raise ConfigError("%s要大于 0" % label)
        for key, var in self.vars.items():
            if isinstance(var, tk.BooleanVar):
                cfg[key] = var.get()
        cfg["api_key"] = self.vars["api_key"].get().strip()
        cfg["base"] = normalize_base(self.vars["base"].get())
        self.vars["base"].set(cfg["base"])  # the address the way it is written to the file
        return cfg

    def query(self):
        base = normalize_base(self.vars["base"].get())
        self.vars["base"].set(base)
        return query_service(base, api_key=self.vars["api_key"].get().strip())

    def describe(self):
        return " providers.%s 下的模型 %s" % (self.vars["provider"].get().strip(), self.vars["model"].get().strip())

    # -- buttons

    def browse(self):
        chosen = filedialog.asksaveasfilename(
            parent=self, title="选择配置文件", defaultextension=self.EXT,
            initialfile=os.path.basename(self.file()), initialdir=os.path.dirname(self.file()) or None,
            filetypes=self.FILETYPES, confirmoverwrite=False)
        if chosen:
            self.path.set(chosen)
            self.load()

    def load(self):
        self.conn.set("")
        try:
            found = self.read(self.file())
        except (ConfigError, OSError) as err:
            self.show_text()
            self.say("读取失败：%s" % err, error=True)
            return
        for key, var in self.vars.items():
            value = (found or self.DEFAULTS)[key]
            var.set(bool(value) if isinstance(var, tk.BooleanVar) else str(value))
        self.show_text()
        self.say("已载入：文件里已有此服务的配置" if found else "已载入：文件里还没有此服务，显示的是默认值")

    def test(self):
        try:
            ids, _ = self.query()
        except (ConfigError, OSError, ValueError) as err:
            self.conn.set("连不上：%s" % why(err))
            return
        self.conn.set("服务在线，模型：" + "、".join(ids))

    def fetch(self):
        try:
            ids, ctx = self.query()
        except (ConfigError, OSError, ValueError) as err:
            self.conn.set("连不上：%s" % why(err))
            return
        if self.vars["model"].get().strip() not in ids:
            self.vars["model"].set(ids[0])
        window = ctx.get(self.vars["model"].get().strip())
        if window:
            self.vars["context"].set(str(window))
            self.fetched(window)
        self.conn.set("已读取：模型 %s，上下文窗口 %s" % (self.vars["model"].get(), window or "未知"))

    def fetched(self, window):
        pass

    def save(self):
        try:
            cfg = self.collect()
            self.write(self.file(), cfg)
        except (ConfigError, OSError) as err:
            messagebox.showerror("没有写入", str(err), parent=self)
            return
        self.load()
        self.say(self.DONE % dict(provider=cfg["provider"], model=cfg["model"]))

    def remove(self):
        what = self.describe()
        if not messagebox.askyesno("移除", "从配置里删掉%s？\n文件里其他内容不变。" % what, parent=self):
            return
        try:
            removed = self.remove_entry(self.file(), self.vars["provider"].get().strip(), self.vars["model"].get().strip())
        except (ConfigError, OSError) as err:
            messagebox.showerror("没有改动", str(err), parent=self)
            return
        self.load()
        self.say("已移除%s" % what if removed else "配置里本来就没有%s" % what)

class OpenCodeTab(ConfigTab):
    DEFAULTS = OPENCODE_DEFAULTS
    NUMBERS = (("context", "上下文窗口"), ("output", "最大输出 token"))
    DONE = "已写入 providers.%(provider)s 下的模型 %(model)s"
    HINT = "只会改动 providers.<provider ID> 和顶层的 model 两处，文件里其他内容和注释保持不变。写入前原文件备份成同名的 .bak。"
    EXT = ".jsonc"
    FILETYPES = [("OpenCode 配置", "*.jsonc *.json"), ("所有文件", "*.*")]
    read = staticmethod(read_opencode)
    write = staticmethod(write_opencode)
    remove_entry = staticmethod(remove_opencode)

    def __init__(self, master):
        super().__init__(master, opencode_default_path())

    def build_form(self):
        d = self.DEFAULTS
        self.entry(0, 1, "provider ID", "provider", d["provider"])
        self.entry(0, 3, "模型 ID", "model", d["model"])
        self.entry(1, 1, "显示名称", "name", d["name"], span=3)
        self.entry(2, 1, "上下文窗口", "context", d["context"])
        self.entry(2, 3, "最大输出 token", "output", d["output"])
        self.check(3, 0, "关闭思考（enable_thinking = false）", "no_think", d["no_think"])
        self.check(3, 2, "设为 OpenCode 默认模型", "default", d["default"])
        self.actions(4)

class CodexTab(ConfigTab):
    DEFAULTS = CODEX_DEFAULTS
    NUMBERS = (("context", "上下文窗口"), ("compact", "自动压缩阈值"))
    DONE = "已写入 [model_providers.%(provider)s] 和顶层的 model 设置（模型 %(model)s）"
    HINT = ("这是 profile 文件：用的时候加上 --profile %(profile)s（也就是文件名去掉 .config.toml）。"
            "要改成 Codex 的全局默认，把路径换成 %%USERPROFILE%%\\.codex\\config.toml。写入前原文件备份成同名的 .bak。")
    GLOBAL_HINT = "这是 Codex 的全局配置：写入会改动顶层的 model 设置和 [model_providers.<provider ID>]，其余内容保持不变。写入前原文件备份成同名的 .bak。"
    EXT = ".toml"
    FILETYPES = [("Codex 配置", "*.toml"), ("所有文件", "*.*")]
    read = staticmethod(read_codex)
    write = staticmethod(write_codex)

    def __init__(self, master):
        super().__init__(master, codex_default_path())

    @staticmethod
    def remove_entry(path, provider, model):
        return remove_codex(path, provider)

    def build_form(self):
        d = self.DEFAULTS
        self.entry(0, 1, "provider ID", "provider", d["provider"])
        self.entry(0, 3, "模型 ID", "model", d["model"])
        self.entry(1, 1, "显示名称", "name", d["name"], span=3)
        self.entry(2, 1, "上下文窗口", "context", d["context"])
        self.entry(2, 3, "自动压缩阈值", "compact", d["compact"])
        self.actions(3)

    def hint_text(self, path):
        profile = codex_profile(path)
        return self.HINT % dict(profile=profile) if profile else self.GLOBAL_HINT

    def fetched(self, window):
        self.vars["compact"].set(str(int(window * 0.8)))

    def describe(self):
        return " model_providers.%s 和顶层的 model 设置" % self.vars["provider"].get().strip()

# ---------------------------------------------------------------- the llama.cpp tab

class ServerTab(ttk.Frame):
    """Starts llama-server with the settings serve.ps1 takes, and watches whether it answers."""

    def __init__(self, master):
        super().__init__(master, padding=12)
        self.proc = None
        self.jobs = []  # open job object handles: closing them is what ends the servers
        self.started_at = 0.0
        self.exit_code = None
        self.health = self.private = self.available = None
        self.port = 9931
        self.applying = False
        self.events = queue.Queue()
        self.closing = threading.Event()
        self.builds = available_builds()
        self.s = {
            "build": tk.StringVar(value=next((b for b in ("b13363", "b12986") if b in self.builds),
                                             self.builds[0] if self.builds else "")),
            "ctx": tk.StringVar(), "kv": tk.StringVar(), "mtp": tk.BooleanVar(value=False),
            "cpu_moe": tk.StringVar(), "batch": tk.StringVar(), "ubatch": tk.StringVar(),
            "verbose": tk.BooleanVar(value=False), "port": tk.StringVar(value="9931"),
            "preset": tk.StringVar(value=CUSTOM), "command": tk.StringVar(value=""),
            "gpu": tk.StringVar(value=""), "status": tk.StringVar(value=""), "detail": tk.StringVar(value=""),
        }
        self.columnconfigure(0, weight=1)
        self.rowconfigure(3, weight=1)
        self._build()
        for name in ("build", "ctx", "kv", "mtp", "cpu_moe", "batch", "ubatch", "verbose"):
            self.s[name].trace_add("write", self._sync)
        self.s["port"].trace_add("write", self._port_changed)
        self.s["command"].trace_add("write", lambda *_: self._show_command())
        self.s["preset"].set("1M 推荐")
        self.apply_preset()
        self.refresh()
        threading.Thread(target=watched, args=(self.closing, self._watch_once, 2.0), daemon=True).start()
        self.poll_id = self.after(150, self.drain)

    def _build(self):
        s = self.s
        params = ttk.LabelFrame(self, text="启动参数", padding=10)
        params.grid(row=0, column=0, sticky="ew")
        for column in (1, 3, 5):
            params.columnconfigure(column, weight=1, uniform="params")

        def label(row, column, text):
            ttk.Label(params, text=text).grid(row=row, column=column - 1, sticky="w", pady=3, padx=(0, 6))

        def combo(row, column, var, values, width, readonly=False):
            ttk.Combobox(params, textvariable=var, values=values, width=width,
                         state="readonly" if readonly else "normal").grid(row=row, column=column, sticky="ew", padx=(0, 14))

        label(0, 1, "构建")
        combo(0, 1, s["build"], self.builds, 10, readonly=True)
        label(0, 3, "上下文（token）")
        combo(0, 3, s["ctx"], ["131072", "262144", "524288", "1048576"], 12)
        label(0, 5, "端口")
        ttk.Entry(params, textvariable=s["port"], width=8).grid(row=0, column=5, sticky="w", padx=(0, 14))

        label(1, 1, "KV 精度")
        combo(1, 1, s["kv"], KV_TYPES, 8, readonly=True)
        label(1, 3, "专家权重放内存的层数")
        ttk.Spinbox(params, textvariable=s["cpu_moe"], from_=0, to=41, width=5).grid(row=1, column=3, sticky="w", padx=(0, 14))
        label(1, 5, "batch / ubatch")
        pair = ttk.Frame(params)
        pair.grid(row=1, column=5, sticky="w", padx=(0, 14))
        ttk.Spinbox(pair, textvariable=s["batch"], from_=256, to=8192, increment=256, width=6).pack(side="left")
        ttk.Spinbox(pair, textvariable=s["ubatch"], from_=256, to=8192, increment=256, width=6).pack(side="left", padx=(4, 0))

        ttk.Checkbutton(params, text="MTP 投机解码（生成快 18–27%，要多占一份计算缓冲）", variable=s["mtp"]).grid(
            row=2, column=0, columnspan=3, sticky="w", pady=(8, 0))
        ttk.Checkbutton(params, text="详细日志（-v，会把模型输出的全文也写进日志）", variable=s["verbose"]).grid(
            row=2, column=3, columnspan=3, sticky="w", pady=(8, 0))

        label(3, 1, "预设")
        box = ttk.Combobox(params, textvariable=s["preset"], values=list(PRESETS) + [CUSTOM], state="readonly", width=12)
        box.grid(row=3, column=1, sticky="w", pady=(8, 0), padx=(0, 14))
        box.bind("<<ComboboxSelected>>", lambda _event: self.apply_preset())
        label(3, 3, "显存占用")
        ttk.Label(params, textvariable=s["gpu"], foreground="#555").grid(row=3, column=3, columnspan=3, sticky="w", pady=(8, 0))

        cmd = ttk.LabelFrame(self, text="命令（和点“启动”等价，也可以在命令行里用）", padding=10)
        cmd.grid(row=1, column=0, sticky="ew", pady=(10, 0))
        cmd.columnconfigure(0, weight=1)
        # two wrapped lines: the whole command stays readable
        self.command_view = tk.Text(cmd, wrap="char", height=2, font=("Consolas", 10), state="disabled",
                                    relief="solid", borderwidth=1)
        self.command_view.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        ttk.Button(cmd, text="复制", command=self.copy_command).grid(row=0, column=1)

        run = ttk.LabelFrame(self, text="服务状态（每 2 秒检查一次 /health）", padding=10)
        run.grid(row=2, column=0, sticky="ew", pady=(10, 0))
        run.columnconfigure(2, weight=1)
        self.lamp = tk.Canvas(run, width=14, height=14, highlightthickness=0)
        self.lamp.grid(row=0, column=0)
        self.lamp.create_oval(2, 2, 12, 12, outline="", fill=GREY, tags="lamp")
        ttk.Label(run, textvariable=s["status"], font=("Segoe UI", 11, "bold")).grid(row=0, column=1, sticky="w", padx=(4, 16))
        ttk.Button(run, text="启动", command=self.start).grid(row=0, column=3, padx=(8, 0))
        ttk.Button(run, text="停止", command=self.stop).grid(row=0, column=4, padx=(8, 0))
        ttk.Label(run, textvariable=s["detail"], foreground="#333").grid(row=1, column=0, columnspan=5, sticky="w", pady=(4, 0))

        ttk.Label(self, foreground="#555", justify="left", wraplength=920, text=(
            "关闭这个窗口会停止由它启动的服务。用别的方式启动的服务（比如 serve.cmd）这里同样能看到状态，"
            "但日志只有本工具启动的服务才有。换参数前要先“停止”。")).grid(row=4, column=0, sticky="w", pady=(6, 0))

        log = ttk.LabelFrame(self, text="日志（出错行红色，警告行橙色，最多保留 4000 行）", padding=6)
        log.grid(row=3, column=0, sticky="nsew", pady=(8, 0))
        log.columnconfigure(0, weight=1)
        log.rowconfigure(0, weight=1)
        self.log_view = tk.Text(log, wrap="none", font=("Consolas", 10), height=12, state="disabled")
        ysb = ttk.Scrollbar(log, orient="vertical", command=self.log_view.yview)
        xsb = ttk.Scrollbar(log, orient="horizontal", command=self.log_view.xview)
        self.log_view.configure(yscrollcommand=ysb.set, xscrollcommand=xsb.set)
        self.log_view.grid(row=0, column=0, sticky="nsew")
        ysb.grid(row=0, column=1, sticky="ns")
        xsb.grid(row=1, column=0, sticky="ew")
        self.log_view.tag_configure("err", foreground="#c00")
        self.log_view.tag_configure("warn", foreground="#a60")
        self.log_view.tag_configure("own", foreground="#006", font=("Consolas", 10, "bold"))
        bar = ttk.Frame(log)
        bar.grid(row=2, column=0, columnspan=2, sticky="w", pady=(6, 0))
        ttk.Button(bar, text="清空日志", command=self.clear_log).pack(side="left")
        ttk.Button(bar, text="保存日志…", command=self.save_log).pack(side="left", padx=(8, 0))
        ttk.Label(bar, text="日志只保存在这个窗口里，关掉窗口就没了；要留底请点“保存日志”。", foreground="#555").pack(
            side="left", padx=(12, 0))

    # -- settings

    def _port_changed(self, *_ignored):
        try:
            self.port = int(self.s["port"].get())
        except ValueError:
            self.port = 0
        self._sync()

    def settings(self):
        s = self.s
        numbers = {}
        for key, label in (("ctx", "上下文"), ("port", "端口"), ("cpu_moe", "专家权重放内存的层数"),
                           ("batch", "batch"), ("ubatch", "ubatch")):
            try:
                numbers[key] = int(s[key].get().strip())
            except ValueError:
                raise ConfigError("%s要填整数" % label)
        if numbers["ctx"] <= 0:
            raise ConfigError("上下文要大于 0")
        if not 1 <= numbers["port"] <= 65535:
            raise ConfigError("端口要在 1 到 65535 之间")
        if not 0 <= numbers["cpu_moe"] <= 41:
            raise ConfigError("专家权重放内存的层数要在 0 到 41 之间")
        if numbers["ubatch"] <= 0 or numbers["ubatch"] > numbers["batch"]:
            raise ConfigError("ubatch 不能大于 batch，两者都要大于 0")
        if s["kv"].get() not in KV_TYPES:
            raise ConfigError("KV 精度只能是 f16、q8_0 或 q4_0")
        if not s["build"].get():
            raise ConfigError("没有找到 llama-server.exe：llama-cuda\\ 下应该有 b13363 这样的构建目录")
        return dict(build=s["build"].get(), kv=s["kv"].get(), mtp=bool(s["mtp"].get()),
                    verbose=bool(s["verbose"].get()), **numbers)

    def apply_preset(self):
        """The preset chosen in the box fills the fields; "自定义" leaves them as they are."""
        name = self.s["preset"].get()
        if name not in PRESETS:
            self._sync()
            return
        self.applying = True
        try:
            for key in ("ctx", "kv", "mtp", "cpu_moe", "batch", "ubatch"):
                value = PRESETS[name][key]
                self.s[key].set(value if isinstance(self.s[key], tk.BooleanVar) else str(value))
        finally:
            self.applying = False
        self._sync()

    def _sync(self, *_ignored):
        """After a change: the command, and which preset the fields add up to."""
        if self.applying:
            return
        try:
            current = self.settings()
        except ConfigError as err:
            self.s["command"].set("（%s）" % err)
            self.s["gpu"].set("")
            self.s["preset"].set(CUSTOM)
            return
        self.s["command"].set(command_line(serve_arguments(current)))
        name = next((name for name, preset in PRESETS.items()
                     if all(current[key] == preset[key] for key in ("ctx", "kv", "mtp", "cpu_moe", "batch", "ubatch"))), CUSTOM)
        self.s["preset"].set(name)
        self.s["gpu"].set(PRESETS[name]["gpu"] if name in PRESETS
                          else "自定义参数：显存占用未测算。启动时勾选“详细日志”，日志里会列出每一块的大小。")

    def _show_command(self):
        self.command_view.configure(state="normal")
        self.command_view.delete("1.0", "end")
        self.command_view.insert("1.0", self.s["command"].get())
        self.command_view.configure(state="disabled")

    def copy_command(self):
        text = self.s["command"].get()
        if not text.startswith("serve.cmd"):
            messagebox.showerror("无法复制", text, parent=self)
            return
        self.clipboard_clear()
        self.clipboard_append(text)
        self.flash("命令已复制到剪贴板")

    def flash(self, text):
        """Shows text in the detail line; the next check puts the server details back."""
        self.s["detail"].set(text)

    # -- the running server

    def alive(self):
        return self.proc is not None and self.proc.poll() is None

    def start(self):
        if self.alive():
            messagebox.showinfo("已经在运行", "本工具启动的服务还在运行，先停止它再换参数。", parent=self)
            return
        try:
            settings = self.settings()
        except ConfigError as err:
            messagebox.showerror("没有启动", str(err), parent=self)
            return
        owner = port_owner(settings["port"])
        if owner is not None:
            if owner[1].lower() != "llama-server":
                messagebox.showerror("没有启动", "端口 %d 已经被 %s（PID %d）占用。换一个端口，或者先停掉那个程序。" % (
                    settings["port"], owner[1], owner[0]), parent=self)
                return
            if not messagebox.askyesno(
                    "已经有服务在运行", "端口 %d 上已经有一个 llama-server（PID %d）在运行。\n要先停掉它，再用这里的参数启动吗？" % (
                        settings["port"], owner[0]), parent=self):
                return
            if not self.stop(ask=False):
                return
        try:
            exe, args = resolve_command(serve_arguments(settings))
        except (ConfigError, ValueError) as err:
            messagebox.showerror("没有启动", str(err), parent=self)
            return
        self.log_line("$ %s %s" % (exe, " ".join(args)), own=True)
        try:
            self.proc = subprocess.Popen(
                [exe, *args], cwd=ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as err:
            messagebox.showerror("没有启动", str(err), parent=self)
            return
        self.jobs.append(_kill_with_parent(self.proc))
        self.started_at = time.time()
        self.exit_code = None
        threading.Thread(target=self.pump, args=(self.proc,), daemon=True).start()
        self.refresh()

    def stop(self, ask=True):
        """Stops the server this tab started, or after a confirmation one that was started another way."""
        if self.alive():
            if ask and not messagebox.askyesno("停止", "停止本工具启动的 llama.cpp 服务？", parent=self):
                return False
            self.proc.terminate()
            try:
                self.proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
            self.refresh()
            return True
        port = self.port
        owner = port_owner(port) if port else None
        if owner is None:
            messagebox.showinfo("没有服务", "端口 %d 上没有 llama-server 在运行。" % port, parent=self)
            return False
        if owner[1].lower() != "llama-server":
            messagebox.showerror("没有停止", "端口 %d 被 %s（PID %d）占用，它不是 llama-server，本工具不会去停它。" % (
                port, owner[1], owner[0]), parent=self)
            return False
        if ask and not messagebox.askyesno(
                "停止", "端口 %d 上的 llama-server（PID %d）不是本工具启动的。\n确定停止它？" % (port, owner[0]), parent=self):
            return False
        try:
            os.kill(owner[0], signal.SIGTERM)
        except OSError as err:
            messagebox.showerror("没有停止", str(err), parent=self)
            return False
        for _ in range(60):
            if not probe(port, timeout=0.5):
                break
            time.sleep(0.25)
        self.refresh()
        return True

    def shutdown(self):
        """When the window closes, the server this tab started goes with it."""
        if self.alive() and not messagebox.askyesno(
                "关闭", "关闭窗口会停止由它启动的 llama.cpp 服务。\n确定关闭？", parent=self):
            return False
        if self.alive():
            self.stop(ask=False)
        self.after_cancel(self.poll_id)
        self.closing.set()
        return True

    # -- background work, which never touches the widgets

    def pump(self, proc):
        """Reads the server's output in its own thread; the lines go through the queue to drain()."""
        for raw in proc.stdout:
            line = log_line_of(raw)
            if line.strip():
                self.events.put(("log", line))
        self.events.put(("exit", proc.wait()))

    def _watch_once(self):
        try:
            info = probe(self.port) if self.port else None
            private = process_memory(self.proc.pid) if self.alive() and process_memory else None
            available = system_available() if system_available else None
        except Exception:
            return
        self.events.put(("health", info, private, available))

    def drain(self):
        try:
            while True:
                kind, *rest = self.events.get_nowait()
                if kind == "log":
                    self.log_line(rest[0])
                elif kind == "exit":
                    self.exit_code = rest[0]
                    self.log_line("$ 服务已退出，代码 %d" % rest[0], own=True)
                    self.refresh()
                elif kind == "health":
                    self.refresh(rest[0], rest[1], rest[2])
        except queue.Empty:
            pass
        self.after_cancel(self.poll_id)  # a second call from elsewhere must not start a second chain
        self.poll_id = self.after(150, self.drain)

    def refresh(self, info=KEEP, private=KEEP, available=KEEP):
        if info is not KEEP:
            self.health = info
        if private is not KEEP:
            self.private = private
        if available is not KEEP:
            self.available = available
        info, private, available = self.health, self.private, self.available
        alive = self.alive()
        if alive:
            if info:
                text, color = "运行中", GREEN
            elif time.time() - self.started_at < 120:
                text, color = "启动中…（加载模型要 15 到 25 秒）", AMBER
            else:
                text, color = "无响应（进程还在，但 /health 没有回答 ok）", RED
        elif info:
            text, color = "运行中（不是本工具启动的）", GREEN
        elif self.exit_code is not None:
            text, color = "已退出（代码 %d）" % self.exit_code, RED
        else:
            text, color = "未运行", GREY
        self.s["status"].set(text)
        self.lamp.itemconfigure("lamp", fill=color)
        parts = []
        if info:
            if info.get("model"):
                parts.append("模型 " + info["model"])
            if info.get("ctx"):
                parts.append("上下文窗口 %s" % format(info["ctx"], ","))
            parts.append("响应 %d ms" % info["ms"])
        if alive:
            parts.append("进程内存 %s" % gib(private))
            parts.append("已运行 " + elapsed(time.time() - self.started_at))
        if available is not None:
            parts.append("系统可用内存 %s" % gib(available))
        parts.append("检查于 " + time.strftime("%H:%M:%S"))
        self.s["detail"].set(" · ".join(parts))

    # -- the log

    def log_line(self, line, own=False):
        view = self.log_view
        view.configure(state="normal")
        if int(view.index("end-1c").split(".")[0]) > 4000:
            view.delete("1.0", "1001.0")
        head = line[:60].lower()
        tags = "own" if own else "err" if " e " in head or "error" in head else "warn" if " w " in head else ()
        view.insert("end", line + "\n", tags)
        view.configure(state="disabled")
        view.see("end")

    def clear_log(self):
        self.log_view.configure(state="normal")
        self.log_view.delete("1.0", "end")
        self.log_view.configure(state="disabled")

    def save_log(self):
        chosen = filedialog.asksaveasfilename(
            parent=self, title="保存日志", defaultextension=".log", initialfile="llama-server.log",
            filetypes=[("日志", "*.log"), ("文本", "*.txt"), ("所有文件", "*.*")])
        if chosen:
            with open(chosen, "w", encoding="utf-8") as fh:
                fh.write(self.log_view.get("1.0", "end-1c"))
            self.flash("日志已保存到 " + chosen)

# ---------------------------------------------------------------- the window

class Tool(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("PyAgentDeck — Qwen4 推理工具")
        self.geometry("1000x840")
        self.minsize(880, 700)
        book = ttk.Notebook(self)
        book.pack(fill="both", expand=True)
        self.server = ServerTab(book)
        self.opencode = OpenCodeTab(book)
        self.codex = CodexTab(book)
        for tab, text in ((self.server, "llama.cpp 服务"), (self.opencode, "OpenCode"), (self.codex, "Codex")):
            book.add(tab, text=text)
        if not self.server.builds:
            book.select(self.opencode)  # a remote-only setup should open on its usable config
        self.protocol("WM_DELETE_WINDOW", self.close)

    def close(self):
        if self.server.shutdown():
            self.destroy()

def main():
    if sys.platform == "win32":
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)  # sharp text on scaled displays
        except OSError:
            pass
    Tool().mainloop()

if __name__ == "__main__":
    main()
