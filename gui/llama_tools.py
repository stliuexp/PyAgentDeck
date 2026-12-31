"""Tkinter app for the local Qwen4 setup and a remote Radiance service.

  * llama.cpp server: start the server with the settings serve.ps1 takes (context length, KV
    precision, MTP, ...), watch whether it answers, and read its log;
  * Remote service: load/unload a model through Radiance's admin API, optionally start/stop its Docker
    container through a restricted SSH command;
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
import urllib.parse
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
import i18n  # noqa: E402
from i18n import tr  # noqa: E402
from radiance_admin import (  # noqa: E402
    STATE_LABELS, RadianceClient, RadianceError, find_model, llama_props_detail, model_detail,
)
from radiance_ssh import SshDockerController, SshError, ssh_available  # noqa: E402
from remote_profile import (  # noqa: E402
    ProfileError, blank_profile, default_profile_path, load_profile, normalize_profile, save_profile, seed_profile,
)
from deck_config import (  # noqa: E402
    DEFAULT_MODEL_PROFILE, UNSET, DeckConfigError, default_config_path, load_config as load_deck_config, update_config,
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GREY, GREEN, AMBER, RED = "#888", "#080", "#c80", "#c00"
KEEP = object()  # "keep the last value" for ServerTab.refresh

# ---------------------------------------------------------------- llama.cpp settings

MODEL_QWEN4 = "qwen4-35b-a3b"
MODEL_MUSE = "muse-glimmer-1.5-30b-abliterated"
MODEL_QWEN4_ULTRA = "qwen4-35b-a3b-ultra-abliterated"

# Models shown at the top of the llama.cpp server tab, in display order.
# Each model owns the presets listed below; preset display strings are the
# keys in PRESETS. The default preset is applied when the operator chooses a
# model from the selector.
MODELS = {
    MODEL_QWEN4: {
        "label": "Qwen4-35B-A3B (original)",
        "presets": [
            "128K 单卡（本机）",
            "256K 双卡（本机）",
            "512K 双卡（本机）",
            "1M 双卡（本机）",
            "1M 推荐",
            "512K 推荐",
            "256K 推荐",
            "128K 默认",
        ],
        "default_preset": "128K 单卡（本机）",
    },
    MODEL_MUSE: {
        "label": "Muse-Glimmer 1.5 30B abliterated",
        "presets": ["128K BF16（本机）", "128K Q8_0（本机）", "1M 双卡 BF16（本机）", "1M 双卡 Q8_0（本机）"],
        "default_preset": "128K BF16（本机）",
    },
    MODEL_QWEN4_ULTRA: {
        "label": "Qwen4-35B-A3B Ultra abliterated (Strata)",
        "presets": ["128K（Strata 本机）"],
        "default_preset": "128K（Strata 本机）",
    },
}
MODEL_ORDER = tuple(MODELS)

# what TUTORIAL.md 3.3 measured; gpu is what the server holds in GPU memory and what is left
PRESETS = {
    "1M 推荐": dict(model=MODEL_QWEN4, ctx=1048576, kv="q8_0", mtp=False, cpu_moe=18, batch=1024, ubatch=1024,
                   gpu="28.6 GiB，余约 4.8 GiB"),
    "512K 推荐": dict(model=MODEL_QWEN4, ctx=524288, kv="q8_0", mtp=True, cpu_moe=8, batch=2048, ubatch=2048,
                     gpu="28.6 GiB，余约 4.8 GiB"),
    "256K 推荐": dict(model=MODEL_QWEN4, ctx=262144, kv="f16", mtp=True, cpu_moe=0, batch=4096, ubatch=2048,
                     gpu="约 30.4 GiB，余约 3 GiB"),
    "128K 默认": dict(model=MODEL_QWEN4, ctx=131072, kv="f16", mtp=True, cpu_moe=0, batch=4096, ubatch=2048,
                     gpu="26.1 GiB，余约 6.5 GiB"),
    # Local presets added for this deployment: 2x Radeon AI PRO R9700 32 GB,
    # llama.cpp b13368 Vulkan.  serve.ps1 chooses one GPU for <=128K and
    # dual-GPU layer split for larger contexts.  Values follow the measured
    # local configuration (q8_0 KV, MTP depth 2, batch 2048 / ubatch 512).
    "1M 双卡（本机）": dict(model=MODEL_QWEN4, ctx=1048576, kv="q8_0", mtp=True, cpu_moe=0, batch=2048, ubatch=512,
                           gpu="双卡 layer：约 46.2 GiB／总 63.7 GiB"),
    "512K 双卡（本机）": dict(model=MODEL_QWEN4, ctx=524288, kv="q8_0", mtp=True, cpu_moe=0, batch=2048, ubatch=512,
                            gpu="双卡 layer：约 35.7 GiB／总 63.7 GiB"),
    "256K 双卡（本机）": dict(model=MODEL_QWEN4, ctx=262144, kv="q8_0", mtp=True, cpu_moe=0, batch=2048, ubatch=512,
                            gpu="双卡 layer：约 30.8 GiB／总 63.7 GiB"),
    "128K 单卡（本机）": dict(model=MODEL_QWEN4, ctx=131072, kv="q8_0", mtp=True, cpu_moe=0, batch=2048, ubatch=512,
                            gpu="单卡 Vulkan0：约 27.4 GiB／总 31.9 GiB"),
    # Local Muse-Glimmer 1.5 30B abliterated presets (text Q4_K_M from
    # satellitedown + the user's mmproj BF16/Q8_0 from orcarouter).  Both
    # combinations passed real text + image inference at 32K and 128K on one
    # R9700 with llama.cpp b13844 (q8_0 KV, batch 4096 / ubatch 2048).
    "128K BF16（本机）": dict(model=MODEL_MUSE, profile="muse-glimmer-bf16", build="b13844",
                                         ctx=131072, kv="q8_0", mtp=False, cpu_moe=0, batch=4096, ubatch=2048,
                                         gpu="单卡 Vulkan0；32K 与 128K 已实测文字+视觉"),
    "128K Q8_0（本机）": dict(model=MODEL_MUSE, profile="muse-glimmer-q8_0", build="b13844",
                                         ctx=131072, kv="q8_0", mtp=False, cpu_moe=0, batch=4096, ubatch=2048,
                                         gpu="单卡 Vulkan0；32K 与 128K 已实测文字+视觉"),
    # Native 1M Muse presets: both run on two R9700 cards with layer split.
    "1M 双卡 BF16（本机）": dict(model=MODEL_MUSE, profile="muse-glimmer-bf16", build="b13844",
                                       ctx=1048576, kv="q8_0", mtp=False, cpu_moe=0, batch=4096, ubatch=2048,
                                       gpu="双卡 layer；1M 已实测文字+视觉"),
    "1M 双卡 Q8_0（本机）": dict(model=MODEL_MUSE, profile="muse-glimmer-q8_0", build="b13844",
                                       ctx=1048576, kv="q8_0", mtp=False, cpu_moe=0, batch=4096, ubatch=2048,
                                       gpu="双卡 layer；1M 已实测文字+视觉"),
    # Native Strata profile (not GGUF): official Strata HIP engine, tested at
    # 128K with PLE-Q4, Vision, MTP and Loop companions.
    "128K（Strata 本机）": dict(model=MODEL_QWEN4_ULTRA, profile=MODEL_QWEN4_ULTRA, build="strata-hip",
                                     ctx=131072, kv="f16", mtp=True, cpu_moe=0, batch=4096, ubatch=2048,
                                     gpu="Strata HIP；单卡 0；128K 已实测文字+视觉"),
}
CUSTOM = "自定义"
KV_TYPES = ("f16", "q8_0", "q4_0")
PROFILE_BUILDS = {
    DEFAULT_MODEL_PROFILE: "b13368",
    "muse-glimmer-bf16": "b13844",
    "muse-glimmer-q8_0": "b13844",
    MODEL_QWEN4_ULTRA: "strata-hip",
}
MODEL_FOR_PROFILE = {
    DEFAULT_MODEL_PROFILE: MODEL_QWEN4,
    "muse-glimmer-bf16": MODEL_MUSE,
    "muse-glimmer-q8_0": MODEL_MUSE,
    MODEL_QWEN4_ULTRA: MODEL_QWEN4_ULTRA,
}
STRATA_PROFILES = {MODEL_QWEN4_ULTRA}
STRATA_BUILD = "strata-hip"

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
    if s.get("profile") and s["profile"] != DEFAULT_MODEL_PROFILE:
        args += ["-ModelProfile", s["profile"]]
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
        raise ConfigError(tr("Could not run serve.ps1: %s") % err)
    lines = out.stdout.decode("utf-8", "replace").strip().splitlines()
    if out.returncode != 0 or not lines:
        first = next((line.strip() for line in out.stderr.decode("utf-8", "replace").splitlines() if line.strip()), "")
        raise ConfigError(first or tr("serve.ps1 did not return a command to run"))
    command = json.loads(lines[-1])
    return command["exe"], [str(arg) for arg in command["args"]]


def stop_strata_service():
    """Stop the Strata runtime through the official Terminal CLI.

    Strata's ``launch --no-tui`` detaches its runtime, so terminating the
    foreground supervisor alone would leave the model process running.
    """
    workspace = os.path.dirname(ROOT)
    terminal = os.path.join(workspace, "strata", "terminal", "current", "bin", "strata.cmd")
    env = os.environ.copy()
    env["STRATA_DATA_DIR"] = os.path.join(workspace, "strata")
    env["STRATA_COMPONENTS_DIR"] = os.path.join(workspace, "strata", "components")
    try:
        result = subprocess.run(
            [terminal, "launch", "--stop", "--output", "json"], env=env,
            capture_output=True, timeout=90, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return False, ""
    output = (result.stdout + b"\n" + result.stderr).decode("utf-8", "replace").strip()
    return result.returncode == 0, output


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
        return tr("HTTP %s (wrong or missing API Key)") % code
    if code:
        return tr("HTTP %s (address must end with /v1)") % code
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
        ttk.Label(top, text=tr("Configuration file")).grid(row=0, column=0, sticky="w")
        ttk.Entry(top, textvariable=self.path).grid(row=0, column=1, sticky="ew", padx=8)
        ttk.Button(top, text=tr("Browse…"), command=self.browse).grid(row=0, column=2)
        ttk.Button(top, text=tr("Reload"), command=self.load).grid(row=0, column=3, padx=(8, 0))
        ttk.Label(self, textvariable=self.hint, foreground="#555", justify="left", wraplength=880).grid(
            row=1, column=0, sticky="w", pady=(6, 0))

        service = ttk.LabelFrame(self, text=tr("Inference service (OpenAI-compatible)"), padding=10)
        service.grid(row=2, column=0, sticky="ew", pady=(10, 8))
        service.columnconfigure(1, weight=1)
        ttk.Label(service, text=tr("API address")).grid(row=0, column=0, sticky="w", pady=3)
        ttk.Entry(service, textvariable=self.vars["base"]).grid(row=0, column=1, sticky="ew", padx=8)
        ttk.Button(service, text=tr("Test connection"), command=self.test).grid(row=0, column=2)
        ttk.Button(service, text=tr("Fetch from service"), command=self.fetch).grid(row=0, column=3, padx=(8, 0))
        ttk.Label(service, text="API Key").grid(row=1, column=0, sticky="w", pady=3)
        ttk.Entry(service, textvariable=self.vars["api_key"], show="•").grid(row=1, column=1, sticky="ew", padx=8)
        ttk.Label(service, text=tr("Leave blank if the service needs no authentication"), foreground="#555").grid(row=1, column=2, columnspan=2, sticky="w")
        ttk.Label(service, textvariable=self.conn, foreground="#555").grid(row=2, column=1, columnspan=3, sticky="w")

        self.form = ttk.LabelFrame(self, text=tr("Values written to the file"), padding=10)
        self.form.grid(row=3, column=0, sticky="ew")
        self.form.columnconfigure(1, weight=3)
        self.form.columnconfigure(3, weight=2)
        self.build_form()

        files = ttk.LabelFrame(self, text=tr("File contents"), padding=6)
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
        ttk.Button(self.form, text=tr("Write / update config"), command=self.save).grid(row=row, column=0, columnspan=2, sticky="w", pady=(12, 4))
        ttk.Button(self.form, text=tr("Remove from config"), command=self.remove).grid(row=row, column=2, columnspan=2, sticky="w", pady=(12, 4))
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
        return tr(self.HINT)

    def retranslate(self):
        self.hint.set(self.hint_text(self.file()))
        self.status.set("")
        self.conn.set("")

    def show_text(self):
        path = self.file()
        self.hint.set(self.hint_text(path))
        try:
            with open(path, encoding="utf-8-sig") as fh:
                shown = fh.read()
        except OSError:
            shown = tr("(File does not exist yet. Click Write / update config to create it.)")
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
            label = tr(label)
            try:
                cfg[key] = int(self.vars[key].get().strip())
            except ValueError:
                raise ConfigError(tr("%s must be an integer") % label)
            if cfg[key] <= 0:
                raise ConfigError(tr("%s must be greater than 0") % label)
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
        return tr(" model under providers.%s: %s") % (self.vars["provider"].get().strip(), self.vars["model"].get().strip())

    # -- buttons

    def browse(self):
        chosen = filedialog.asksaveasfilename(
            parent=self, title=tr("Choose configuration file"), defaultextension=self.EXT,
            initialfile=os.path.basename(self.file()), initialdir=os.path.dirname(self.file()) or None,
            filetypes=[(tr(label), pattern) for label, pattern in self.FILETYPES], confirmoverwrite=False)
        if chosen:
            self.path.set(chosen)
            self.load()

    def load(self):
        self.conn.set("")
        try:
            found = self.read(self.file())
        except (ConfigError, OSError) as err:
            self.show_text()
            self.say(tr("Load failed: %s") % err, error=True)
            return
        for key, var in self.vars.items():
            value = (found or self.DEFAULTS)[key]
            var.set(bool(value) if isinstance(var, tk.BooleanVar) else str(value))
        self.show_text()
        self.say(tr("Loaded the service configuration from the file") if found else tr("Loaded: this service is not in the file yet; showing defaults"))

    def test(self):
        try:
            ids, _ = self.query()
        except (ConfigError, OSError, ValueError) as err:
            self.conn.set(tr("Cannot connect: %s") % why(err))
            return
        self.conn.set(tr("Service online; models: ") + tr(", ").join(ids))

    def fetch(self):
        try:
            ids, ctx = self.query()
        except (ConfigError, OSError, ValueError) as err:
            self.conn.set(tr("Cannot connect: %s") % why(err))
            return
        if self.vars["model"].get().strip() not in ids:
            self.vars["model"].set(ids[0])
        window = ctx.get(self.vars["model"].get().strip())
        if window:
            self.vars["context"].set(str(window))
            self.fetched(window)
        self.conn.set(tr("Fetched: model %s, context window %s") % (self.vars["model"].get(), window or tr("Unknown")))

    def fetched(self, window):
        pass

    def save(self):
        try:
            cfg = self.collect()
            self.write(self.file(), cfg)
        except (ConfigError, OSError) as err:
            messagebox.showerror(tr("Nothing written"), str(err), parent=self)
            return
        self.load()
        self.say(tr(self.DONE) % dict(provider=cfg["provider"], model=cfg["model"]))

    def remove(self):
        what = self.describe()
        if not messagebox.askyesno(tr("Remove"), tr("Remove %s from the config?\nOther content in the file stays unchanged.") % what, parent=self):
            return
        try:
            removed = self.remove_entry(self.file(), self.vars["provider"].get().strip(), self.vars["model"].get().strip())
        except (ConfigError, OSError) as err:
            messagebox.showerror(tr("Nothing changed"), str(err), parent=self)
            return
        self.load()
        self.say(tr("Removed %s") % what if removed else tr("The config did not contain %s") % what)


# ---------------------------------------------------------------- remote Radiance service

class RemoteTab(ttk.Frame):
    """Load/unload a Radiance model through its admin API and optionally control its container."""

    POLL_SECONDS = 2.0
    SSH_POLL_SECONDS = 5.0

    def __init__(self, master, config=UNSET, config_path=None):
        super().__init__(master, padding=12)
        self.columnconfigure(0, weight=1)
        self.config_path = config_path or default_config_path()
        self.config_error = None
        configured = config
        if configured is UNSET:  # direct use: read the project config lazily
            try:
                loaded = load_deck_config(self.config_path)
            except DeckConfigError as err:
                loaded, self.config_error = None, str(err)
            configured = (loaded or {}).get("remote")
        self.profile_path = default_profile_path()
        self.profile = None
        self.generation = 0
        self._snapshot = None
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self.events = queue.Queue()
        self.closing = threading.Event()
        self.busy = None
        self.cooldown = False
        self.fleet = None
        self.llama_props = None
        self._fetched_models = None
        self.http_error = None
        self.ssh_state = None
        self.ssh_error = None
        self._build()
        self._load_initial(configured)
        threading.Thread(target=self._watch_loop, daemon=True).start()
        self.poll_id = self.after(150, self.drain)
        self._render_status()
        self._render_ssh_detail()
        self._refresh_controls()

    def _build(self):
        self.vars = {
            "base_url": tk.StringVar(),
            "api_key": tk.StringVar(),
            "model": tk.StringVar(),
            "ssh_enabled": tk.BooleanVar(value=False),
            "ssh_host": tk.StringVar(),
            "ssh_port": tk.StringVar(value="22"),
            "ssh_user": tk.StringVar(),
            "ssh_key": tk.StringVar(),
            "ssh_known": tk.StringVar(),
        }
        self.state_text = tk.StringVar(value=tr("Not connected"))
        self.detail_text = tk.StringVar()
        self.ssh_detail = tk.StringVar(value=tr("SSH container control disabled"))
        self.action_text = tk.StringVar()
        self.model_info_text = tk.StringVar(value=tr(
            "Paste an API/admin URL or a full /v1/models link, then click Fetch model info."))

        conn = ttk.LabelFrame(self, text=tr("Radiance admin connection"), padding=10)
        conn.grid(row=0, column=0, sticky="ew")
        conn.columnconfigure(1, weight=1)
        ttk.Label(conn, text=tr("API / admin URL")).grid(row=0, column=0, sticky="w", pady=3)
        ttk.Entry(conn, textvariable=self.vars["base_url"]).grid(row=0, column=1, sticky="ew", padx=8)
        self.fetch_button = ttk.Button(conn, text=tr("Fetch model info"), command=self.fetch_models)
        self.fetch_button.grid(row=0, column=2, columnspan=2, sticky="w", padx=(0, 0))
        ttk.Label(conn, text="API Key").grid(row=1, column=0, sticky="w", pady=3)
        ttk.Entry(conn, textvariable=self.vars["api_key"], show="•").grid(row=1, column=1, columnspan=3, sticky="ew", padx=8)
        ttk.Label(conn, text=tr("Model ID")).grid(row=2, column=0, sticky="w", pady=3)
        self.model_box = ttk.Combobox(conn, textvariable=self.vars["model"], values=[])
        self.model_box.grid(row=2, column=1, columnspan=3, sticky="ew", padx=8)
        bar = ttk.Frame(conn)
        bar.grid(row=3, column=0, columnspan=4, sticky="w", pady=(8, 0))
        ttk.Button(bar, text=tr("Save and connect"), command=self.save_and_connect).pack(side="left")
        ttk.Button(bar, text=tr("Refresh now"), command=self.refresh_now).pack(side="left", padx=(8, 0))
        ttk.Label(conn, textvariable=self.model_info_text, foreground="#555", justify="left",
                  wraplength=900).grid(row=4, column=1, columnspan=3, sticky="w", padx=8, pady=(5, 0))

        status = ttk.LabelFrame(self, text=tr("Model status (Radiance native admin API)"), padding=10)
        status.grid(row=1, column=0, sticky="ew", pady=(10, 0))
        status.columnconfigure(2, weight=1)
        self.lamp = tk.Canvas(status, width=14, height=14, highlightthickness=0)
        self.lamp.grid(row=0, column=0)
        self.lamp.create_oval(2, 2, 12, 12, outline="", fill=GREY, tags="lamp")
        ttk.Label(status, textvariable=self.state_text, font=("Segoe UI", 11, "bold")).grid(
            row=0, column=1, sticky="w", padx=(4, 16))
        self.load_button = ttk.Button(status, text=tr("Load model"), command=self.load_model)
        self.load_button.grid(row=0, column=3, padx=(8, 0))
        self.unload_button = ttk.Button(status, text=tr("Unload model"), command=self.unload_model)
        self.unload_button.grid(row=0, column=4, padx=(8, 0))
        ttk.Label(status, textvariable=self.detail_text, foreground="#333", justify="left",
                  wraplength=900).grid(row=1, column=0, columnspan=5, sticky="w", pady=(4, 0))
        ttk.Label(status, foreground="#555", justify="left", wraplength=900, text=(
            tr("\"Unload model\" releases VRAM while the Radiance container keeps running; the next inference request may load it again on demand. To keep it stopped, use \"Stop container\" below."))).grid(row=2, column=0, columnspan=5, sticky="w", pady=(6, 0))

        ssh = ttk.LabelFrame(self, text=tr("Optional: hard SSH container control (restricted fixed actions)"), padding=10)
        ssh.grid(row=2, column=0, sticky="ew", pady=(10, 0))
        ssh.columnconfigure(1, weight=1)
        ssh.columnconfigure(3, weight=1)
        ssh.columnconfigure(5, weight=1)
        ttk.Checkbutton(ssh, text=tr("Enable SSH container control (requires a dedicated public key and remote /usr/local/sbin/pyagentdeck-radiance)"),
                        variable=self.vars["ssh_enabled"]).grid(row=0, column=0, columnspan=6, sticky="w")
        ttk.Label(ssh, text=tr("Host")).grid(row=1, column=0, sticky="w", pady=3)
        ttk.Entry(ssh, textvariable=self.vars["ssh_host"]).grid(row=1, column=1, sticky="ew", padx=(6, 12))
        ttk.Label(ssh, text=tr("Port")).grid(row=1, column=2, sticky="w")
        ttk.Entry(ssh, textvariable=self.vars["ssh_port"], width=7).grid(row=1, column=3, sticky="w", padx=(6, 12))
        ttk.Label(ssh, text=tr("User")).grid(row=1, column=4, sticky="w")
        ttk.Entry(ssh, textvariable=self.vars["ssh_user"]).grid(row=1, column=5, sticky="ew", padx=(6, 0))
        ttk.Label(ssh, text=tr("Private key path")).grid(row=2, column=0, sticky="w", pady=3)
        ttk.Entry(ssh, textvariable=self.vars["ssh_key"]).grid(row=2, column=1, columnspan=4, sticky="ew", padx=(6, 12))
        ttk.Button(ssh, text=tr("Browse…"), command=self.browse_key).grid(row=2, column=5, sticky="w")
        ttk.Label(ssh, text="known_hosts").grid(row=3, column=0, sticky="w", pady=3)
        ttk.Entry(ssh, textvariable=self.vars["ssh_known"]).grid(row=3, column=1, columnspan=5, sticky="ew", padx=(6, 0))
        self.ssh_buttons = ttk.Frame(ssh)
        self.ssh_buttons.grid(row=4, column=0, columnspan=6, sticky="w", pady=(8, 0))
        self.start_button = ttk.Button(self.ssh_buttons, text=tr("Start container"), command=self.start_container)
        self.start_button.pack(side="left")
        self.stop_button = ttk.Button(self.ssh_buttons, text=tr("Stop container"), command=self.stop_container)
        self.stop_button.pack(side="left", padx=(8, 0))
        self.ssh_detail_label = ttk.Label(ssh, textvariable=self.ssh_detail, foreground="#555",
                                          justify="left", wraplength=900)
        self.ssh_detail_label.grid(row=5, column=0, columnspan=6, sticky="w", pady=(6, 0))

        self.action_label = ttk.Label(self, textvariable=self.action_text, foreground="#333",
                                      justify="left", wraplength=900)
        self.action_label.grid(row=3, column=0, sticky="w", pady=(8, 0))

    # -- profile

    def _set_inputs(self, profile):
        self.vars["base_url"].set(profile["base_url"])
        self.vars["api_key"].set(profile["api_key"])
        self.vars["model"].set(profile["model"])
        ssh = profile["ssh"]
        self.vars["ssh_enabled"].set(bool(ssh["enabled"]))
        self.vars["ssh_host"].set(ssh["host"])
        self.vars["ssh_port"].set(str(ssh["port"]))
        self.vars["ssh_user"].set(ssh["user"])
        self.vars["ssh_key"].set(ssh["key_path"])
        self.vars["ssh_known"].set(ssh["known_hosts_path"])

    def _load_initial(self, configured=None):
        """Fill the tab from the project config's remote section, else the per-user profile.

        A complete remote section in config\\pyagentdeck.json is the first choice;
        without it the saved profile (or the OpenCode/Codex seed) works as before.
        """
        seeded = False
        source = None
        profile = None
        if self.config_error:
            self._say(self.config_error, error=True)
        if isinstance(configured, dict) and configured.get("base_url") and configured.get("model"):
            profile, source = configured, "config"
        else:
            try:
                profile = load_profile(self.profile_path)
                if profile is not None:
                    source = "saved"
            except ProfileError as err:
                self._say(str(err), error=True)
                profile = None
            if profile is None and not os.environ.get("PYAGENTDECK_REMOTE_CONFIG"):
                profile = seed_profile()
                if profile["base_url"]:
                    source, seeded = "seed", True
            if profile is None:
                profile = blank_profile()
        if profile["base_url"] and profile["model"]:
            self._adopt(profile)
            if seeded:
                self._say(tr("Prefilled from the existing OpenCode/Codex config; click Save and connect to persist it."))
            elif source == "config":
                self._say(tr("Loaded connection settings from project config %s") % self.config_path)
        else:
            self.profile = None
            self._set_inputs(profile)

    def _collect_profile(self):
        base = normalize_base(self.vars["base_url"].get())
        model = self.vars["model"].get().strip()
        if not model or model.split() != [model] or "/" in model:
            raise ConfigError(tr("Model ID cannot be empty or contain slashes or spaces"))
        try:
            port = int(self.vars["ssh_port"].get().strip())
        except ValueError:
            raise ConfigError(tr("SSH port must be a whole number from 1 to 65535")) from None
        if not 1 <= port <= 65535:
            raise ConfigError(tr("SSH port must be a whole number from 1 to 65535"))
        enabled = bool(self.vars["ssh_enabled"].get())
        host = self.vars["ssh_host"].get().strip()
        if enabled and not host:
            host = urllib.parse.urlsplit(base).hostname or ""
            self.vars["ssh_host"].set(host)
        return {
            "base_url": base,
            "api_key": self.vars["api_key"].get().strip(),
            "model": model,
            "ssh": {
                "enabled": enabled,
                "host": host,
                "port": port,
                "user": self.vars["ssh_user"].get().strip(),
                "key_path": self.vars["ssh_key"].get().strip(),
                "known_hosts_path": self.vars["ssh_known"].get().strip(),
            },
        }

    def _adopt(self, profile):
        profile = normalize_profile(profile)
        self.profile = profile
        self._set_inputs(profile)
        self.generation += 1
        self.busy = None
        self.cooldown = False
        self.fleet = None
        self.llama_props = None
        self.http_error = None
        self.ssh_state = None
        self.ssh_error = None
        with self._lock:
            self._snapshot = ((self.generation, normalize_profile(profile))
                              if profile["base_url"] and profile["model"] else None)
        self._wake.set()
        self._render_status()
        self._render_ssh_detail()
        self._refresh_controls()

    def save_and_connect(self):
        if self.busy:
            self._say(tr("A remote operation is in progress; wait for it to finish before saving connection settings."), error=True)
            return
        try:
            profile = self._collect_profile()
        except ConfigError as err:
            self._say(tr("Not saved: %s") % err, error=True)
            return
        problems = []
        saved = False
        try:
            profile = save_profile(self.profile_path, profile)
            saved = True
        except ProfileError as err:
            problems.append(str(err))
        try:
            update_config(self.config_path, remote=profile)
            saved = True
        except DeckConfigError as err:
            problems.append(str(err))
        if not saved:
            self._say(tr("Not saved: %s") % "; ".join(problems), error=True)
            return
        self._adopt(profile)
        if problems:
            self._say(tr("Configuration saved, but some files could not be updated: %s") % "; ".join(problems), error=True)
        else:
            self._say(tr("Configuration saved; connecting…"))
        if profile["ssh"]["enabled"]:
            ok, reason = ssh_available(profile["ssh"])
            if not ok:
                self.ssh_error = reason
                self._render_ssh_detail()
                self._say(tr("Configuration saved, but SSH is unavailable: %s") % reason, error=True)

    def refresh_now(self):
        if self.profile and self.profile["base_url"] and self.profile["model"]:
            self._say(tr("Refreshing service status…"))
            self._wake.set()
        else:
            self._say(tr("Fill in the API address and model ID, then Save and connect"), error=True)

    def fetch_models(self):
        """Read the model list and context windows from a pasted API/admin URL.

        Unlike the OpenCode/Codex config tabs, whose Fetch button only fills
        their form, this also fills the remote service tab's Model ID chooser.
        A full .../v1/models, .../v1/chat/completions or .../v1/responses link
        is accepted as well as the usual .../v1 base, an admin URL such as
        .../admin/fleet or a management link with a reverse-proxy prefix.
        """
        try:
            base = normalize_base(self.vars["base_url"].get())
            self.vars["base_url"].set(base)
        except ConfigError as err:
            self._say(tr("Cannot read model info: %s") % why(err), error=True)
            return
        api_key = self.vars["api_key"].get().strip()
        query_error = None
        try:
            ids, windows = query_service(base, timeout=5.0, api_key=api_key)
        except (ConfigError, OSError, ValueError) as err:
            ids, windows, query_error = [], {}, err
        if not ids:
            # A Radiance admin link can also list the models through
            # /admin/fleet even when its OpenAI /models route is absent.
            fleet_ids, fleet_windows = self._admin_fleet_models(base, api_key)
            if fleet_ids:
                ids, windows = fleet_ids, fleet_windows
            elif query_error is not None:
                self._say(tr("Cannot read model info: %s") % why(query_error), error=True)
                return
        if not ids:
            self._say(tr("Cannot read model info: the service returned no models"), error=True)
            return
        self.model_box.configure(values=ids)
        if self.vars["model"].get().strip() not in ids:
            self.vars["model"].set(ids[0])
        self._fetched_models = (ids, windows)
        self._render_model_info()
        self._say(tr("Fetched model info from %s; choose a model, then Save and connect") % base)

    @staticmethod
    def _admin_fleet_models(base, api_key):
        """(ids, windows) from Radiance's /admin/fleet, or ([], {}) if unavailable."""
        try:
            fleet = RadianceClient(base, api_key, timeout=5.0).fleet()
        except RadianceError:
            return [], {}
        ids, windows = [], {}
        for row in fleet.get("models") or []:
            if not isinstance(row, dict):
                continue
            model_id = str(row.get("id") or "").strip()
            if not model_id or model_id in ids:
                continue
            ids.append(model_id)
            for key in ("n_ctx", "context_length", "max_context_length", "max_model_len"):
                window = row.get(key)
                if isinstance(window, (int, float)) and window > 0:
                    windows[model_id] = int(window)
                    break
        return ids, windows

    def _render_model_info(self):
        if not self._fetched_models:
            self.model_info_text.set(tr(
                "Paste an API/admin URL or a full /v1/models link, then click Fetch model info."))
            return
        ids, windows = self._fetched_models
        details = []
        for model_id in ids:
            window = windows.get(model_id)
            window_text = format(window, ",") if window else tr("Unknown")
            details.append("%s (%s)" % (model_id, tr("Context window %s") % window_text))
        self.model_info_text.set(tr("Fetched %d models: %s") % (len(ids), " · ".join(details)))

    def browse_key(self):
        chosen = filedialog.askopenfilename(parent=self, title=tr("Choose dedicated SSH private key"),
                                            initialdir=os.path.dirname(self.vars["ssh_key"].get()) or None)
        if chosen:
            self.vars["ssh_key"].set(chosen)

    # -- background work

    def _watch_loop(self):
        last_ssh = 0.0
        seen_generation = None
        while not self.closing.is_set():
            with self._lock:
                snap = self._snapshot
            if snap:
                generation, profile = snap
                if generation != seen_generation:
                    seen_generation = generation
                    last_ssh = 0.0
                client = RadianceClient(profile["base_url"], profile["api_key"])
                try:
                    fleet = client.fleet()
                except RadianceError as err:
                    props = None
                    if err.kind == "not_found":
                        try:
                            props = client.props()
                        except RadianceError:
                            props = None
                    if props is not None:
                        last_ssh = 0.0
                        self.events.put((generation, "llama_props", props))
                    else:
                        self.events.put((generation, "fleet_error", err))
                        if err.kind in ("network", "timeout") and profile["ssh"]["enabled"]:
                            now = time.monotonic()
                            if now - last_ssh >= self.SSH_POLL_SECONDS:
                                last_ssh = now
                                try:
                                    payload = SshDockerController(profile["ssh"]).status()
                                except SshError as ssh_err:
                                    self.events.put((generation, "ssh_error", str(ssh_err)))
                                else:
                                    self.events.put((generation, "ssh_status", payload))
                else:
                    last_ssh = 0.0
                    self.events.put((generation, "fleet", fleet))
            self._wake.wait(self.POLL_SECONDS)
            self._wake.clear()

    def _say(self, message, error=False):
        self.action_text.set(message)
        self.action_label.configure(foreground=RED if error else GREEN)

    def drain(self):
        try:
            while True:
                generation, kind, payload = self.events.get_nowait()
                if generation != self.generation:
                    continue
                if kind == "fleet":
                    self.fleet = payload
                    self.llama_props = None
                    self.http_error = None
                    self.ssh_state = None
                    self.ssh_error = None
                    self.cooldown = False
                elif kind == "fleet_error":
                    self.fleet = None
                    self.llama_props = None
                    self.http_error = payload
                    if payload.kind not in ("network", "timeout"):
                        self.ssh_state = None
                elif kind == "llama_props":
                    self.fleet = None
                    self.llama_props = payload
                    self.http_error = None
                    self.ssh_state = None
                    self.ssh_error = None
                    self.cooldown = False
                elif kind == "ssh_status":
                    self.ssh_state = payload
                    self.ssh_error = None
                    self.cooldown = False
                elif kind == "ssh_error":
                    self.ssh_state = None
                    self.ssh_error = payload
                elif kind == "action_done":
                    ok, message = payload
                    self.busy = None
                    self.cooldown = bool(ok)
                    if ok:
                        # Do not show the pre-action snapshot as if it were current.
                        self.fleet = None
                        self.llama_props = None
                        self.http_error = None
                        self.ssh_state = None
                        self.ssh_error = None
                    self._say(message, error=not ok)
                    self._wake.set()
        except queue.Empty:
            pass
        self._render_status()
        self._render_ssh_detail()
        self._refresh_controls()
        if not self.closing.is_set():
            self.after_cancel(self.poll_id)
            self.poll_id = self.after(150, self.drain)

    def _start_action(self, label, work, done_text):
        if self.busy or not self.profile:
            return
        self.busy = label
        self.cooldown = False
        self._say(label)
        self._render_status()
        self._refresh_controls()
        generation = self.generation
        profile = normalize_profile(self.profile)

        def runner():
            try:
                message = done_text(work(profile))
            except Exception as err:  # noqa: BLE001 - report any action failure in the window
                self.events.put((generation, "action_done", (False, str(err) or err.__class__.__name__)))
            else:
                self.events.put((generation, "action_done", (True, message)))

        threading.Thread(target=runner, daemon=True).start()

    # -- actions

    def load_model(self):
        if self.busy or not self.profile:
            return
        model = self.profile["model"]

        def work(profile):
            return RadianceClient(profile["base_url"], profile["api_key"]).load_model(model)

        def done(result):
            state = result.get("state") if isinstance(result, dict) else None
            return tr("Requested model load%s; waiting for service readiness…") % (
                tr(" (%s)") % state if state else "")

        self._start_action(tr("Loading the model…"), work, done)

    def unload_model(self):
        if self.busy or not self.profile:
            return
        row = self._model_row()
        active = ""
        if isinstance(row, dict):
            active = tr("\n%d requests running, %d waiting.") % (
                int(row.get("in_flight") or 0), int(row.get("waiting") or 0))
        if not messagebox.askyesno(
                tr("Unload model"),
                tr("Unloading releases VRAM and interrupts requests that are loading or waiting.%s\nUnload %s?")
                % (active, self.profile["model"]), parent=self):
            return
        model = self.profile["model"]

        def work(profile):
            return RadianceClient(profile["base_url"], profile["api_key"]).unload_model(model)

        def done(result):
            state = result.get("state") if isinstance(result, dict) else None
            if state in ("cold", "parked"):
                return tr("Model unloaded; VRAM released.")
            return tr("Requested model unload (%s); waiting for Radiance to finish…") % (state or tr("in progress"))

        self._start_action(tr("Unloading the model…"), work, done)

    def start_container(self):
        if self.busy or not self.profile:
            return

        def work(profile):
            return SshDockerController(profile["ssh"]).start()

        def done(result):
            state = result.get("state") or "?"
            return tr("Container started (%s); waiting for API and model readiness…") % state

        self._start_action(tr("Starting radiance-qwen4 container…"), work, done)

    def stop_container(self):
        if self.busy or not self.profile:
            return
        if not messagebox.askyesno(
                tr("Stop container"),
                tr("Stopping radiance-qwen4 interrupts all inference requests and makes OpenCode and Codex temporarily unavailable.\nStop it?"),
                parent=self):
            return

        def work(profile):
            return SshDockerController(profile["ssh"]).stop()

        def done(result):
            return tr("Container stopped (%s).") % (result.get("state") or "exited")

        self._start_action(tr("Stopping radiance-qwen4 container…"), work, done)

    # -- rendering

    def _model_row(self):
        if not isinstance(self.fleet, dict) or not self.profile:
            return None
        return find_model(self.fleet, self.profile["model"])

    @staticmethod
    def _container_text(payload):
        if not isinstance(payload, dict):
            return tr("Unknown")
        state = str(payload.get("state") or "?")
        labels = {"running": tr("Running"), "exited": tr("Stopped"), "created": tr("Created (not started)"), "dead": tr("Stopped (dead)"),
                  "restarting": tr("Restarting"), "paused": tr("Paused"), "not_found": tr("Not created"), "removing": tr("Removing")}
        text = labels.get(state, state)
        health = payload.get("health")
        if state == "running" and health not in (None, "none"):
            text += tr(" · health ") + str(health)
        exit_code = payload.get("exit_code")
        if state in ("exited", "dead") and exit_code not in (None, 0):
            text += tr(" · exit code %s") % exit_code
        return text

    def _render_status(self):
        color = GREY
        status = tr("Not connected")
        detail = ""
        row = self._model_row()
        profile = self.profile
        if self.busy:
            status = self.busy
            color = AMBER
            if isinstance(row, dict):
                detail = model_detail(row, self.fleet)
            elif self.http_error:
                detail = str(self.http_error)
        elif isinstance(self.llama_props, dict) and profile:
            alias = self.llama_props.get("model_alias")
            if alias and alias != profile["model"]:
                status = tr("llama.cpp service online, but model %s was not found") % profile["model"]
                color = AMBER
            else:
                status, color = tr("Running (llama.cpp)"), GREEN
            detail = llama_props_detail(self.llama_props)
        elif isinstance(self.fleet, dict) and profile:
            if row is None:
                ids = [str(m.get("id")) for m in self.fleet.get("models", []) if isinstance(m, dict) and m.get("id")]
                status = tr("Service online, but model %s was not found") % profile["model"]
                color = AMBER
                detail = tr("Available models: ") + (tr(", ").join(ids) if ids else tr("(none)"))
            else:
                state = str(row.get("state") or "?")
                state_key = STATE_LABELS.get(state)
                status = tr(state_key) if state_key else tr("State: %s") % state
                color = {"resident": GREEN, "loading": AMBER, "closing": AMBER, "failed": RED,
                         "cold": GREY, "parked": GREY}.get(state, AMBER)
                detail = model_detail(row, self.fleet)
        elif self.http_error is not None:
            err = self.http_error
            if err.kind in ("auth", "not_found", "invalid", "http"):
                status = {"auth": tr("Authentication failed"), "not_found": tr("Admin interface unavailable"), "invalid": tr("Unexpected service response")}.get(
                    err.kind, tr("Remote service error"))
                color = RED
                detail = str(err)
            else:
                ssh_state = (self.ssh_state or {}).get("state")
                if ssh_state == "running":
                    status, color = tr("Container running, but API unreachable"), RED
                elif ssh_state in ("exited", "dead", "created", "paused"):
                    status, color = tr("Container stopped") if ssh_state != "paused" else tr("Container paused"), GREY
                elif ssh_state == "restarting":
                    status, color = tr("Container restarting"), AMBER
                elif ssh_state == "not_found":
                    status, color = tr("Container not found"), RED
                elif profile and profile["ssh"]["enabled"] and self.ssh_error:
                    status, color = tr("Cannot connect to remote service"), RED
                else:
                    status, color = tr("Cannot connect to API"), GREY
                detail = str(err)
                if self.ssh_state:
                    detail += tr("; container state: ") + self._container_text(self.ssh_state)
                elif self.ssh_error:
                    detail += tr("; SSH: ") + self.ssh_error
        elif profile and profile["base_url"] and profile["model"]:
            status = tr("Checking service status…")
            color = AMBER
            detail = tr("Waiting for Radiance /admin/fleet response")
        self.state_text.set(status)
        self.detail_text.set(detail)
        self.lamp.itemconfigure("lamp", fill=color)

    def _render_ssh_detail(self):
        profile = self.profile
        if not profile or not profile["ssh"]["enabled"]:
            self.ssh_detail.set(tr("SSH container control is disabled; native API model control is unaffected."))
            self.ssh_detail_label.configure(foreground="#555")
            return
        if self.llama_props is not None:
            self.ssh_detail.set(tr("SSH container controls belong to Radiance's Docker setup; the llama.cpp backend is managed by its own systemd service."))
            self.ssh_detail_label.configure(foreground="#555")
            return
        ok, reason = ssh_available(profile["ssh"])
        if not ok:
            self.ssh_detail.set(tr("Incomplete SSH configuration: ") + reason)
            self.ssh_detail_label.configure(foreground=RED)
        elif self.ssh_error:
            self.ssh_detail.set(tr("SSH: ") + self.ssh_error)
            self.ssh_detail_label.configure(foreground=RED)
        elif self.ssh_state:
            self.ssh_detail.set(tr("Container: ") + self._container_text(self.ssh_state))
            self.ssh_detail_label.configure(foreground=GREEN if self.ssh_state.get("state") == "running" else AMBER)
        elif self.fleet is not None:
            self.ssh_detail.set(tr("SSH: configured (HTTP online, container running)"))
            self.ssh_detail_label.configure(foreground="#555")
        else:
            self.ssh_detail.set(tr("SSH: waiting for status"))
            self.ssh_detail_label.configure(foreground="#555")

    def _refresh_controls(self):
        busy = bool(self.busy or self.cooldown)
        row = self._model_row()
        state = row.get("state") if isinstance(row, dict) else None
        model_ready = self.fleet is not None and row is not None and not busy
        self.load_button.configure(state="normal" if model_ready and state in ("cold", "parked", "failed") else "disabled")
        self.unload_button.configure(state="normal" if model_ready and state in (
            "resident", "loading", "parked", "failed") else "disabled")
        ssh_ready = False
        if self.profile and self.profile["ssh"]["enabled"]:
            ssh_ready, _reason = ssh_available(self.profile["ssh"])
        ssh_usable = bool(ssh_ready and not busy and self.llama_props is None)
        ssh_state = (self.ssh_state or {}).get("state")
        online = self.fleet is not None
        running = online or ssh_state in ("running", "restarting")
        stopped = ssh_state in ("exited", "created", "dead", "paused", "not_found")
        self.start_button.configure(state="normal" if ssh_usable and stopped else "disabled")
        self.stop_button.configure(state="normal" if ssh_usable and running else "disabled")

    def retranslate(self):
        self._render_status()
        self._render_ssh_detail()
        self._refresh_controls()
        self._render_model_info()
        self.action_text.set("")

    def shutdown(self):
        if self.closing.is_set():
            return True
        self.closing.set()
        self._wake.set()
        try:
            self.after_cancel(self.poll_id)
        except Exception:  # noqa: BLE001 - the widget may already be destroyed
            pass
        return True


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
        self.entry(0, 3, tr("Model ID"), "model", d["model"])
        self.entry(1, 1, tr("Display name"), "name", d["name"], span=3)
        self.entry(2, 1, tr("Context window"), "context", d["context"])
        self.entry(2, 3, tr("Max output tokens"), "output", d["output"])
        self.check(3, 0, tr("Disable thinking (enable_thinking = false)"), "no_think", d["no_think"])
        self.check(3, 2, tr("Set as OpenCode default model"), "default", d["default"])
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
        self.entry(0, 3, tr("Model ID"), "model", d["model"])
        self.entry(1, 1, tr("Display name"), "name", d["name"], span=3)
        self.entry(2, 1, tr("Context window"), "context", d["context"])
        self.entry(2, 3, tr("Auto-compact threshold"), "compact", d["compact"])
        self.actions(3)

    def hint_text(self, path):
        profile = codex_profile(path)
        return tr(self.HINT) % dict(profile=profile) if profile else tr(self.GLOBAL_HINT)

    def fetched(self, window):
        self.vars["compact"].set(str(int(window * 0.8)))

    def describe(self):
        return tr(" model_providers.%s and top-level model settings") % self.vars["provider"].get().strip()

# ---------------------------------------------------------------- the llama.cpp tab

class ServerTab(ttk.Frame):
    """Starts llama-server with the settings serve.ps1 takes, and watches whether it answers."""

    def __init__(self, master, config=UNSET, config_path=None):
        super().__init__(master, padding=12)
        self.config_path = config_path or default_config_path()
        self.config_error = None
        configured = config
        if configured is UNSET:  # direct use: read the project config lazily
            try:
                loaded = load_deck_config(self.config_path)
            except DeckConfigError as err:
                loaded, self.config_error = None, str(err)
            configured = (loaded or {}).get("llama_server")
        configured = dict(configured) if isinstance(configured, dict) else {}
        self.proc = None
        self.jobs = []  # open job object handles: closing them is what ends the servers
        self.started_at = 0.0
        self.exit_code = None
        self.health = self.private = self.available = None
        self.port = 9931
        self.applying = False
        self.strata_active = False
        self.events = queue.Queue()
        self.closing = threading.Event()
        self.builds = available_builds()  # builds that can actually be started from this project
        self.build_choices = list(self.builds)
        if STRATA_BUILD not in self.build_choices:
            self.build_choices.append(STRATA_BUILD)  # Strata uses its own HIP engine, not llama-cuda
        if configured.get("build") and configured["build"] not in self.build_choices:
            self.build_choices.insert(0, configured["build"])  # saved/remote build: selectable, not startable
        preferred_build = PROFILE_BUILDS.get(configured.get("profile") or DEFAULT_MODEL_PROFILE, "b13368")
        configured_profile = configured.get("profile") or DEFAULT_MODEL_PROFILE
        configured_model = MODEL_FOR_PROFILE.get(configured_profile, MODEL_QWEN4)
        if preferred_build == STRATA_BUILD:
            initial_build = STRATA_BUILD
        else:
            initial_build = next((b for b in (preferred_build, "b13368", "b13363", "b12986") if b in self.builds),
                                 self.builds[0] if self.builds else (configured.get("build") or ""))
        self.s = {
            "model": tk.StringVar(value=configured_model),
            "profile": tk.StringVar(value=configured_profile),
            "build": tk.StringVar(value=initial_build),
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
        if configured:
            self._apply_config(configured)
        else:
            self.select_model(DEFAULT_MODEL_PROFILE if DEFAULT_MODEL_PROFILE in MODELS else MODEL_ORDER[0])
        self.refresh()
        threading.Thread(target=watched, args=(self.closing, self._watch_once, 2.0), daemon=True).start()
        self.poll_id = self.after(150, self.drain)

    def _build(self):
        s = self.s
        params = ttk.LabelFrame(self, text=tr("Launch parameters"), padding=10)
        params.grid(row=0, column=0, sticky="ew")
        for column in (1, 3, 5):
            params.columnconfigure(column, weight=1, uniform="params")

        def label(row, column, text):
            ttk.Label(params, text=text).grid(row=row, column=column - 1, sticky="w", pady=3, padx=(0, 6))

        def combo(row, column, var, values, width, readonly=False):
            ttk.Combobox(params, textvariable=var, values=values, width=width,
                         state="readonly" if readonly else "normal").grid(row=row, column=column, sticky="ew", padx=(0, 14))

        # First choose the model; the Preset list below is then restricted to
        # that model's presets. Build, context and the remaining parameters
        # come after these two selectors.
        label(0, 1, tr("Model"))
        self.model_box = ttk.Combobox(
            params, values=[tr(MODELS[model]["label"]) for model in MODEL_ORDER],
            state="readonly", width=48)
        self.model_box.set(tr(MODELS[s["model"].get()]["label"]))
        self.model_box.grid(row=0, column=1, columnspan=5, sticky="ew", padx=(0, 14))
        self.model_box.bind("<<ComboboxSelected>>", self._model_selected)

        label(1, 1, tr("Preset"))
        self.preset_box = ttk.Combobox(
            params, textvariable=s["preset"], values=self._preset_choices(s["model"].get()),
            state="readonly", width=34)
        self.preset_box.grid(row=1, column=1, sticky="w", pady=(8, 0), padx=(0, 14))
        self.preset_box.bind("<<ComboboxSelected>>", lambda _event: self.apply_preset())
        label(1, 3, tr("VRAM usage"))
        ttk.Label(params, textvariable=s["gpu"], foreground="#555").grid(row=1, column=3, columnspan=3, sticky="w", pady=(8, 0))

        label(2, 1, tr("Build"))
        combo(2, 1, s["build"], self.build_choices, 10, readonly=True)
        label(2, 3, tr("Context (tokens)"))
        combo(2, 3, s["ctx"], ["131072", "262144", "524288", "1048576"], 12)
        label(2, 5, tr("Port"))
        ttk.Entry(params, textvariable=s["port"], width=8).grid(row=2, column=5, sticky="w", padx=(0, 14))

        label(3, 1, tr("KV type"))
        combo(3, 1, s["kv"], KV_TYPES, 8, readonly=True)
        label(3, 3, tr("Expert layers kept in system memory"))
        ttk.Spinbox(params, textvariable=s["cpu_moe"], from_=0, to=41, width=5).grid(row=3, column=3, sticky="w", padx=(0, 14))
        label(3, 5, "batch / ubatch")
        pair = ttk.Frame(params)
        pair.grid(row=3, column=5, sticky="w", padx=(0, 14))
        ttk.Spinbox(pair, textvariable=s["batch"], from_=256, to=8192, increment=256, width=6).pack(side="left")
        ttk.Spinbox(pair, textvariable=s["ubatch"], from_=256, to=8192, increment=256, width=6).pack(side="left", padx=(4, 0))

        ttk.Checkbutton(params, text=tr("MTP speculative decoding (18–27 percent faster generation, uses an extra compute buffer)"), variable=s["mtp"]).grid(
            row=4, column=0, columnspan=3, sticky="w", pady=(8, 0))
        ttk.Checkbutton(params, text=tr("Verbose log (-v also writes full model output to the log)"), variable=s["verbose"]).grid(
            row=4, column=3, columnspan=3, sticky="w", pady=(8, 0))

        cmd = ttk.LabelFrame(self, text=tr("Command (same as clicking Start; also usable on the command line)"), padding=10)
        cmd.grid(row=1, column=0, sticky="ew", pady=(10, 0))
        cmd.columnconfigure(0, weight=1)
        # two wrapped lines: the whole command stays readable
        self.command_view = tk.Text(cmd, wrap="char", height=2, font=("Consolas", 10), state="disabled",
                                    relief="solid", borderwidth=1)
        self.command_view.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        ttk.Button(cmd, text=tr("Copy"), command=self.copy_command).grid(row=0, column=1)
        ttk.Button(cmd, text=tr("Save to config"), command=self.save_to_config).grid(row=0, column=2, padx=(8, 0))

        run = ttk.LabelFrame(self, text=tr("Service status (checks /health every 2 seconds)"), padding=10)
        run.grid(row=2, column=0, sticky="ew", pady=(10, 0))
        run.columnconfigure(2, weight=1)
        self.lamp = tk.Canvas(run, width=14, height=14, highlightthickness=0)
        self.lamp.grid(row=0, column=0)
        self.lamp.create_oval(2, 2, 12, 12, outline="", fill=GREY, tags="lamp")
        ttk.Label(run, textvariable=s["status"], font=("Segoe UI", 11, "bold")).grid(row=0, column=1, sticky="w", padx=(4, 16))
        ttk.Button(run, text=tr("Start"), command=self.start).grid(row=0, column=3, padx=(8, 0))
        ttk.Button(run, text=tr("Stop"), command=self.stop).grid(row=0, column=4, padx=(8, 0))
        ttk.Label(run, textvariable=s["detail"], foreground="#333").grid(row=1, column=0, columnspan=5, sticky="w", pady=(4, 0))

        ttk.Label(self, foreground="#555", justify="left", wraplength=920, text=(
            tr("Closing this window stops a service it started. Services started elsewhere (e.g. serve.cmd) are still shown here, but logs exist only for services this tool started. Stop the service before changing parameters."))).grid(row=4, column=0, sticky="w", pady=(6, 0))

        log = ttk.LabelFrame(self, text=tr("Log (errors red, warnings orange, keeps at most 4000 lines)"), padding=6)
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
        ttk.Button(bar, text=tr("Clear log"), command=self.clear_log).pack(side="left")
        ttk.Button(bar, text=tr("Save log…"), command=self.save_log).pack(side="left", padx=(8, 0))
        ttk.Label(bar, text=tr("The log is kept only in this window and is lost when it closes; click Save log to keep a copy."), foreground="#555").pack(
            side="left", padx=(12, 0))

    # -- model and preset selection

    def _model_label(self, model_id):
        return tr(MODELS[model_id]["label"])

    def _preset_choices(self, model_id):
        """The preset list for one model, plus the custom entry."""
        return [tr(name) for name in MODELS.get(model_id, {}).get("presets", [])] + [tr(CUSTOM)]

    def _model_selected(self, _event=None):
        """The user picked a model: switch the preset list and apply its default preset."""
        if self.applying:
            return
        label = self.model_box.get()
        model = next((mid for mid in MODEL_ORDER if self._model_label(mid) == label), None)
        if model and model != self.s["model"].get():
            self.select_model(model)

    def select_model(self, model_id, preset=None):
        """Choose a model, restrict the preset list to it, and apply a preset."""
        if model_id not in MODELS:
            raise ConfigError("Unknown model: %s" % model_id)
        chosen = preset or MODELS[model_id].get("default_preset")
        self.applying = True
        try:
            self.s["model"].set(model_id)
            self.model_box.set(self._model_label(model_id))
            self.preset_box.configure(values=self._preset_choices(model_id))
        finally:
            self.applying = False
        if chosen:
            self.s["preset"].set(tr(chosen))
            self.apply_preset()
        else:
            self._sync()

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
        for key, label in (("ctx", tr("Context")), ("port", tr("Port")), ("cpu_moe", tr("Expert layers kept in system memory")),
                           ("batch", "batch"), ("ubatch", "ubatch")):
            try:
                numbers[key] = int(s[key].get().strip())
            except ValueError:
                raise ConfigError(tr("%s must be an integer") % label)
        if numbers["ctx"] <= 0:
            raise ConfigError(tr("Context must be greater than 0"))
        if not 1 <= numbers["port"] <= 65535:
            raise ConfigError(tr("Port must be between 1 and 65535"))
        if not 0 <= numbers["cpu_moe"] <= 41:
            raise ConfigError(tr("Expert layers kept in memory must be between 0 and 41"))
        if numbers["ubatch"] <= 0 or numbers["ubatch"] > numbers["batch"]:
            raise ConfigError(tr("ubatch cannot be greater than batch; both must be greater than 0"))
        if s["kv"].get() not in KV_TYPES:
            raise ConfigError(tr("KV type must be f16, q8_0 or q4_0"))
        if not s["build"].get():
            raise ConfigError(tr("llama-server.exe not found: llama-cuda\\ should contain a build directory such as b13363"))
        result = dict(build=s["build"].get(), kv=s["kv"].get(), mtp=bool(s["mtp"].get()),
                      verbose=bool(s["verbose"].get()), **numbers)
        if s["profile"].get() and s["profile"].get() != DEFAULT_MODEL_PROFILE:
            result["profile"] = s["profile"].get()
        return result

    def _apply_config(self, values):
        """Fill the launch fields from a validated config llama_server section."""
        self.applying = True
        try:
            profile = values.get("profile") or DEFAULT_MODEL_PROFILE
            model = MODEL_FOR_PROFILE.get(profile, MODEL_QWEN4)
            self.s["profile"].set(profile)
            self.s["model"].set(model)
            self.model_box.set(self._model_label(model))
            self.preset_box.configure(values=self._preset_choices(model))
            for key in ("build", "ctx", "kv", "cpu_moe", "batch", "ubatch", "port"):
                if values.get(key) not in (None, ""):
                    self.s[key].set(str(values[key]))
            for key in ("mtp", "verbose"):
                if key in values:
                    self.s[key].set(bool(values[key]))
        finally:
            self.applying = False
        self._sync()

    def save_to_config(self):
        """Write the current launch fields to the llama_server section, keeping the remote one."""
        try:
            settings = self.settings()
            update_config(self.config_path, llama_server=settings)
        except (ConfigError, DeckConfigError) as err:
            messagebox.showerror(tr("Not saved"), str(err), parent=self)
            return
        self.flash(tr("Saved launch settings to %s") % self.config_path)

    def apply_preset(self):
        """The preset chosen in the box fills the fields; "自定义" leaves them as they are."""
        chosen = self.s["preset"].get()
        name = next((key for key in PRESETS if chosen in (key, tr(key))), None)
        if name is None:
            self._sync()
            return
        self.applying = True
        try:
            target_profile = PRESETS[name].get("profile", DEFAULT_MODEL_PROFILE)
            target_model = PRESETS[name].get("model") or MODEL_FOR_PROFILE.get(target_profile, MODEL_QWEN4)
            self.s["model"].set(target_model)
            self.model_box.set(self._model_label(target_model))
            self.preset_box.configure(values=self._preset_choices(target_model))
            for key in ("ctx", "kv", "mtp", "cpu_moe", "batch", "ubatch"):
                value = PRESETS[name][key]
                self.s[key].set(value if isinstance(self.s[key], tk.BooleanVar) else str(value))
            self.s["profile"].set(target_profile)
            target_build = PRESETS[name].get("build") or PROFILE_BUILDS.get(target_profile)
            if target_build and (target_build in self.build_choices or target_build == self.s["build"].get()):
                self.s["build"].set(target_build)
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
            self.s["command"].set(tr("(%s)") % err)
            self.s["gpu"].set("")
            self.s["preset"].set(tr(CUSTOM))
            return
        self.s["command"].set(command_line(serve_arguments(current)))
        current_profile = current.get("profile", DEFAULT_MODEL_PROFILE)
        current_build = current["build"]
        current_model = MODEL_FOR_PROFILE.get(current_profile)
        if current_model and current_model != self.s["model"].get():
            self.s["model"].set(current_model)
            self.model_box.set(self._model_label(current_model))
            self.preset_box.configure(values=self._preset_choices(current_model))
        current_model = self.s["model"].get()
        candidates = MODELS.get(current_model, {}).get("presets", [])
        name = next((name for name in candidates
                     if name in PRESETS and PRESETS[name].get("profile", DEFAULT_MODEL_PROFILE) == current_profile
                     and (PRESETS[name].get("build") or PROFILE_BUILDS.get(PRESETS[name].get("profile", DEFAULT_MODEL_PROFILE))) == current_build
                     and all(current[key] == PRESETS[name][key] for key in ("ctx", "kv", "mtp", "cpu_moe", "batch", "ubatch"))), CUSTOM)
        self.s["preset"].set(tr(name))
        self.s["gpu"].set(tr(PRESETS[name]["gpu"]) if name in PRESETS
                          else tr("Custom parameters: VRAM usage unknown. Enable Verbose log when starting; the log lists the size of each block."))

    def _show_command(self):
        self.command_view.configure(state="normal")
        self.command_view.delete("1.0", "end")
        self.command_view.insert("1.0", self.s["command"].get())
        self.command_view.configure(state="disabled")

    def copy_command(self):
        text = self.s["command"].get()
        if not text.startswith("serve.cmd"):
            messagebox.showerror(tr("Cannot copy"), text, parent=self)
            return
        self.clipboard_clear()
        self.clipboard_append(text)
        self.flash(tr("Command copied to clipboard"))

    def flash(self, text):
        """Shows text in the detail line; the next check puts the server details back."""
        self.s["detail"].set(text)

    # -- the running server

    def alive(self):
        return self.proc is not None and self.proc.poll() is None

    def start(self):
        if self.alive():
            messagebox.showinfo(tr("Already running"), tr("The service started by this tool is still running; stop it before changing parameters."), parent=self)
            return
        try:
            settings = self.settings()
        except ConfigError as err:
            messagebox.showerror(tr("Not started"), str(err), parent=self)
            return
        strata_requested = settings.get("profile") in STRATA_PROFILES
        if not strata_requested and settings["build"] not in self.builds:
            messagebox.showerror(tr("Not started"), tr(
                "llama-server.exe not found: llama-cuda\\%s\\llama-server.exe. Install that build next to this project or choose another build.") % (
                settings["build"]), parent=self)
            return
        owner = port_owner(settings["port"])
        if owner is not None:
            if owner[1].lower() != "llama-server":
                messagebox.showerror(tr("Not started"), tr("Port %d is already used by %s (PID %d). Choose another port or stop that process first.") % (
                    settings["port"], owner[1], owner[0]), parent=self)
                return
            if not messagebox.askyesno(
                    tr("Service already running"), tr("A llama-server (PID %d) is already running on port %d.\nStop it and start again with these parameters?") % (
                        settings["port"], owner[0]), parent=self):
                return
            if not self.stop(ask=False):
                return
        try:
            exe, args = resolve_command(serve_arguments(settings))
        except (ConfigError, ValueError) as err:
            messagebox.showerror(tr("Not started"), str(err), parent=self)
            return
        self.log_line("$ %s %s" % (exe, " ".join(args)), own=True)
        try:
            self.proc = subprocess.Popen(
                [exe, *args], cwd=ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as err:
            messagebox.showerror(tr("Not started"), str(err), parent=self)
            return
        self.strata_active = strata_requested
        try:
            update_config(self.config_path, llama_server=settings)  # remember what was started
        except DeckConfigError as err:
            self.log_line(tr("$ Could not save launch settings to project config: %s") % err, own=True)
        self.jobs.append(_kill_with_parent(self.proc))
        self.started_at = time.time()
        self.exit_code = None
        threading.Thread(target=self.pump, args=(self.proc,), daemon=True).start()
        self.refresh()

    def stop(self, ask=True):
        """Stops the server this tab started, or after a confirmation one that was started another way."""
        if self.alive():
            prompt = ("Stop the Strata service started by this tool?" if self.strata_active
                      else "Stop the llama.cpp service started by this tool?")
            if ask and not messagebox.askyesno(tr("Stop"), tr(prompt), parent=self):
                return False
            if self.strata_active:
                stopped, output = stop_strata_service()
                for line in output.splitlines():
                    if line.strip():
                        self.log_line(line, own=True)
                if not stopped:
                    self.log_line("$ strata launch --stop did not confirm the stop; ending the supervisor", own=True)
                self.strata_active = False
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
            messagebox.showinfo(tr("No service"), tr("No llama-server is running on port %d.") % port, parent=self)
            return False
        if owner[1].lower() != "llama-server":
            messagebox.showerror(tr("Not stopped"), tr("Port %d is used by %s (PID %d), which is not llama-server; this tool will not stop it.") % (
                port, owner[1], owner[0]), parent=self)
            return False
        if ask and not messagebox.askyesno(
                tr("Stop"), tr("The llama-server (PID %d) on port %d was not started by this tool.\nStop it anyway?") % (port, owner[0]), parent=self):
            return False
        try:
            os.kill(owner[0], signal.SIGTERM)
        except OSError as err:
            messagebox.showerror(tr("Not stopped"), str(err), parent=self)
            return False
        for _ in range(60):
            if not probe(port, timeout=0.5):
                break
            time.sleep(0.25)
        self.refresh()
        return True

    def shutdown(self):
        """When the window closes, the server this tab started goes with it."""
        prompt = ("Closing stops the Strata service started by this tool.\nClose anyway?" if self.strata_active
                  else "Closing stops the llama.cpp service started by this tool.\nClose anyway?")
        if self.alive() and not messagebox.askyesno(tr("Close"), tr(prompt), parent=self):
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
            private = (process_memory(self.proc.pid)
                       if self.alive() and process_memory and not self.strata_active else None)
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
                    self.log_line(tr("$ Service exited with code %d") % rest[0], own=True)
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
                text, color = tr("Running"), GREEN
            elif time.time() - self.started_at < 120:
                text, color = tr("Starting… (loading the model takes 15 to 25 seconds)"), AMBER
            else:
                text, color = tr("Not responding (process is alive, but /health did not return ok)"), RED
        elif info:
            text, color = tr("Running (started outside this tool)"), GREEN
        elif self.exit_code is not None:
            text, color = tr("Exited (code %d)") % self.exit_code, RED
        else:
            text, color = tr("Not running"), GREY
        self.s["status"].set(text)
        self.lamp.itemconfigure("lamp", fill=color)
        parts = []
        if info:
            if info.get("model"):
                parts.append(tr("Model ") + info["model"])
            if info.get("ctx"):
                parts.append(tr("Context window %s") % format(info["ctx"], ","))
            parts.append(tr("Response %d ms") % info["ms"])
        if alive:
            parts.append(tr("Process memory %s") % gib(private))
            parts.append(tr("Up ") + elapsed(time.time() - self.started_at))
        if available is not None:
            parts.append(tr("System memory available %s") % gib(available))
        parts.append(tr("Checked at ") + time.strftime("%H:%M:%S"))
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
            parent=self, title=tr("Save log"), defaultextension=".log", initialfile="llama-server.log",
            filetypes=[(tr("Log"), "*.log"), (tr("Text"), "*.txt"), (tr("All files"), "*.*")])
        if chosen:
            with open(chosen, "w", encoding="utf-8") as fh:
                fh.write(self.log_view.get("1.0", "end-1c"))
            self.flash(tr("Log saved to ") + chosen)

    def retranslate(self):
        model = self.s["model"].get()
        self.model_box.configure(values=[self._model_label(mid) for mid in MODEL_ORDER])
        if model in MODELS:
            self.model_box.set(self._model_label(model))
            self.preset_box.configure(values=self._preset_choices(model))
        chosen = i18n.to_msgid(self.s["preset"].get())
        candidates = MODELS.get(model, {}).get("presets", [])
        key = next((name for name in candidates if i18n.to_msgid(name) == chosen), None)
        self.s["preset"].set(tr(key) if key else tr(CUSTOM))
        self._sync()
        self.refresh()

# ---------------------------------------------------------------- the window

class Tool(tk.Tk):
    def __init__(self):
        super().__init__()
        i18n.init_language()
        self.title(tr("PyAgentDeck — Qwen4 Inference Tools"))
        self.geometry("1000x840")
        self.minsize(880, 700)
        self.config_path = default_config_path()
        self.config_error = None
        try:
            self.config = load_deck_config(self.config_path)
        except DeckConfigError as err:
            self.config = None
            self.config_error = str(err)
        saved = self.config or {}
        top = ttk.Frame(self)
        top.pack(fill="x", padx=10, pady=(8, 0))
        self.language_label = ttk.Label(top, text=tr("Language"))
        self.language_label.pack(side="left")
        self.language_var = tk.StringVar()
        self.language_box = ttk.Combobox(top, textvariable=self.language_var, state="readonly", width=26)
        self.language_box.pack(side="left", padx=(8, 0))
        self.language_box.bind("<<ComboboxSelected>>", self._language_selected)
        self._set_language_choices()
        self.book = ttk.Notebook(self)
        self.book.pack(fill="both", expand=True)
        self.server = ServerTab(self.book, config=saved.get("llama_server"), config_path=self.config_path)
        self.remote = RemoteTab(self.book, config=saved.get("remote"), config_path=self.config_path)
        self.opencode = OpenCodeTab(self.book)
        self.codex = CodexTab(self.book)
        for tab, text in ((self.server, tr("llama.cpp server")), (self.remote, tr("Remote service")),
                          (self.opencode, "OpenCode"), (self.codex, "Codex")):
            self.book.add(tab, text=text)
        if not self.server.builds:
            self.book.select(self.remote)  # a remote-only setup should open on remote control
        self.config_text = tk.StringVar(value="")
        self.config_label = ttk.Label(self, textvariable=self.config_text, justify="left", wraplength=960)
        self._update_config_banner()
        self.protocol("WM_DELETE_WINDOW", self.close)

    def _update_config_banner(self):
        """Say which project config was read, or why it could not be; hidden when there is none."""
        if self.config_error:
            self.config_text.set(tr("Project config error: %s") % self.config_error)
            self.config_label.configure(foreground=RED)
            if not self.config_label.winfo_manager():
                self.config_label.pack(fill="x", padx=10, pady=(4, 0), before=self.book)
        elif self.config is not None:
            self.config_text.set(tr("Loaded project config: %s") % self.config_path)
            self.config_label.configure(foreground=GREEN)
            if not self.config_label.winfo_manager():
                self.config_label.pack(fill="x", padx=10, pady=(4, 0), before=self.book)
        else:
            self.config_text.set("")
            self.config_label.pack_forget()

    def _set_language_choices(self):
        choices = i18n.language_choices()
        self._language_by_label = {label: preference for preference, label in choices}
        self.language_box.configure(values=[label for _preference, label in choices])
        current = next((label for preference, label in choices if preference == i18n.get_preference()), choices[0][1])
        self.language_var.set(current)

    def _language_selected(self, _event=None):
        preference = self._language_by_label.get(self.language_var.get())
        if preference is None or preference == i18n.get_preference():
            return
        try:
            i18n.set_preference(preference)
        except OSError as err:
            messagebox.showerror(tr("Language"), tr("Could not save the language preference: %s") % err, parent=self)
            self._set_language_choices()
            return
        self._apply_language()

    def _apply_language(self):
        self.title(tr("PyAgentDeck — Qwen4 Inference Tools"))
        for tab in (self.server, self.remote, self.opencode, self.codex):
            tab.retranslate()
        for tab_id, text in zip(self.book.tabs(), (tr("llama.cpp server"), tr("Remote service"), "OpenCode", "Codex")):
            self.book.tab(tab_id, text=text)
        i18n.retranslate_widgets(self)
        self._update_config_banner()
        self._set_language_choices()

    def close(self):
        if self.server.shutdown():
            self.remote.shutdown()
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
