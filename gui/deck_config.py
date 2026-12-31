"""Project-local settings in <project>/config/pyagentdeck.json.

The window reads this file once at startup.  Its ``llama_server`` section fills
the local llama.cpp server tab (launch parameters and port) and its ``remote``
section fills the remote-service tab (same shape as the per-user remote
profile).  Saving in either tab updates the matching section and keeps the
other one, so a fresh checkout that is given this file starts connected without
typing the settings again.

The file may hold an API key and machine-specific paths, so it is ignored by
git; only config/pyagentdeck.example.json is tracked.  From the command line:

    python gui\\deck_config.py --show
    python gui\\deck_config.py --detect http://127.0.0.1:8080 --write

``--detect`` reads a running llama.cpp service (/props, /v1/models and, on
Windows, the launch command of the process that owns the port) and writes the
two sections.  PYAGENTDECK_CONFIG overrides the file path (used by tests).
"""
import argparse
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

from i18n import tr
from remote_profile import (
    ProfileError, blank_profile, normalize_profile, restrict_permissions,
)

CONFIG_DIR = "config"
CONFIG_FILE = "pyagentdeck.json"
EXAMPLE_FILE = "pyagentdeck.example.json"
CONFIG_VERSION = 1
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KV_TYPES = ("f16", "q8_0", "q4_0")
DEFAULT_MODEL_PROFILE = "qwen4-35b-a3b"
UNSET = object()  # "argument not given" for partial updates and lazy loading

# What a detected service gets when its launch command does not state a value.
# batch/ubatch follow this project's serve.ps1; llama.cpp itself defaults lower.
DETECTED_DEFAULTS = {
    "build": "", "ctx": 131072, "kv": "f16", "mtp": False, "cpu_moe": 0,
    "batch": 4096, "ubatch": 2048, "verbose": False, "port": 9931,
}
_NUMBER_FIELDS = (
    ("ctx", "Context"),
    ("port", "Port"),
    ("cpu_moe", "Expert layers kept in system memory"),
    ("batch", "batch"),
    ("ubatch", "ubatch"),
)


class DeckConfigError(Exception):
    """The project configuration cannot be read, validated or written."""


# ---------------------------------------------------------------- normalizing

def default_config_path():
    override = os.environ.get("PYAGENTDECK_CONFIG")
    if override:
        return override
    return os.path.join(PROJECT_ROOT, CONFIG_DIR, CONFIG_FILE)


def blank_config():
    return {"version": CONFIG_VERSION, "llama_server": None, "remote": None}


def normalize_llama_server(raw):
    """A validated copy of the local llama.cpp section, or None when absent.

    Missing keys take this project's normal (128K preset) values, so a minimal
    section such as {"port": 8080} is valid.
    """
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise DeckConfigError(tr("llama_server in the project config must be a JSON object"))
    server = dict(DETECTED_DEFAULTS)
    build = raw.get("build", "")
    if build is None:
        build = ""
    if not isinstance(build, str):
        raise DeckConfigError(tr("llama_server.build must be a string"))
    server["build"] = build.strip()
    for key, label in _NUMBER_FIELDS:
        value = raw.get(key, DETECTED_DEFAULTS[key])
        if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
            raise DeckConfigError(tr("%s must be an integer") % tr(label))
        try:
            server[key] = int(value)
        except (TypeError, ValueError):
            raise DeckConfigError(tr("%s must be an integer") % tr(label)) from None
    if server["ctx"] <= 0:
        raise DeckConfigError(tr("Context must be greater than 0"))
    if not 1 <= server["port"] <= 65535:
        raise DeckConfigError(tr("Port must be between 1 and 65535"))
    if not 0 <= server["cpu_moe"] <= 41:
        raise DeckConfigError(tr("Expert layers kept in memory must be between 0 and 41"))
    if server["ubatch"] <= 0 or server["ubatch"] > server["batch"]:
        raise DeckConfigError(tr("ubatch cannot be greater than batch; both must be greater than 0"))
    kv = raw.get("kv", "f16")
    if not isinstance(kv, str) or kv not in KV_TYPES:
        raise DeckConfigError(tr("KV type must be f16, q8_0 or q4_0"))
    server["kv"] = kv
    for key in ("mtp", "verbose"):
        value = raw.get(key, DETECTED_DEFAULTS[key])
        if not isinstance(value, bool):
            raise DeckConfigError(tr("llama_server.%s must be true or false") % key)
        server[key] = value
    profile = raw.get("profile", "")
    if profile is None:
        profile = ""
    if not isinstance(profile, str):
        raise DeckConfigError(tr("llama_server.profile must be a string"))
    profile = profile.strip()
    if profile == DEFAULT_MODEL_PROFILE:
        profile = ""  # default stays implicit so existing config files are unchanged
    result = {key: server[key] for key in (
        "build", "ctx", "kv", "mtp", "cpu_moe", "batch", "ubatch", "verbose", "port")}
    if profile:
        result["profile"] = profile
    return result


def _normalize_remote(raw):
    if raw is None:
        return None
    try:
        return normalize_profile(raw)
    except ProfileError as err:
        raise DeckConfigError(str(err)) from None


def normalize_config(raw):
    """The known sections of a config object; unknown keys are dropped."""
    if not isinstance(raw, dict):
        raise DeckConfigError(tr("Project config must be a JSON object"))
    config = blank_config()
    config["llama_server"] = normalize_llama_server(raw.get("llama_server"))
    config["remote"] = _normalize_remote(raw.get("remote"))
    return config


# ---------------------------------------------------------------- reading and writing

def load_config(path=None):
    """The saved project config, or None when the file does not exist yet."""
    path = path or default_config_path()
    try:
        with open(path, encoding="utf-8-sig") as fh:
            raw = json.load(fh)
    except FileNotFoundError:
        return None
    except ValueError as err:
        raise DeckConfigError(tr("Project config %s is not valid JSON: %s") % (path, err)) from None
    except OSError as err:
        raise DeckConfigError(tr("Failed to read project config %s: %s") % (path, err)) from None
    return normalize_config(raw)


def save_config(path, config):
    """Validate and atomically write the whole config, tightening file permissions."""
    path = path or default_config_path()
    config = normalize_config(config)
    folder = os.path.dirname(os.path.abspath(path))
    tmp = path + ".tmp"
    try:
        os.makedirs(folder, exist_ok=True)
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(config, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(tmp, path)
        restrict_permissions(path)
    except OSError as err:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        raise DeckConfigError(tr("Failed to save project config %s: %s") % (path, err)) from None
    return config


def update_config(path=None, *, llama_server=UNSET, remote=UNSET):
    """Replace the given section(s) in the file, leaving the other one untouched."""
    path = path or default_config_path()
    config = load_config(path) or blank_config()
    if llama_server is not UNSET:
        config["llama_server"] = normalize_llama_server(llama_server)
    if remote is not UNSET:
        config["remote"] = _normalize_remote(remote)
    return save_config(path, config)


# ---------------------------------------------------------------- detecting a running service

def _origin(target):
    """(scheme://host:port, port) for a service address; bare host:port is accepted."""
    text = (target or "").strip()
    if not text:
        raise DeckConfigError(tr("Invalid service address: %s") % target)
    if "://" not in text:
        text = "http://" + text
    parts = urllib.parse.urlsplit(text)
    try:
        port = parts.port
    except ValueError:
        raise DeckConfigError(tr("Invalid service address: %s") % target) from None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise DeckConfigError(tr("Invalid service address: %s") % target)
    port = port or (443 if parts.scheme == "https" else 80)
    return "%s://%s" % (parts.scheme, parts.netloc), port


def _get_json(url, timeout):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except (OSError, ValueError, urllib.error.URLError) as err:
        raise DeckConfigError(str(err)) from None


def probe_service(target, timeout=3.0):
    """GET /props and /v1/models from a service; one of them answering is enough."""
    origin, port = _origin(target)
    details = {"origin": origin, "port": port, "props": None, "models": None, "problems": []}
    for key, path in (("props", "/props"), ("models", "/v1/models")):
        try:
            payload = _get_json(origin + path, timeout)
        except DeckConfigError as err:
            details["problems"].append("%s: %s" % (path, err))
        else:
            if isinstance(payload, dict):
                details[key] = payload
            else:
                details["problems"].append("%s: %s" % (path, tr("response was not a JSON object")))
    if details["props"] is None and details["models"] is None:
        raise DeckConfigError(tr("No llama.cpp service answered at %s (%s)") % (
            origin, "; ".join(details["problems"])))
    return details


def _models_info(payload):
    """(model id, context window) from /v1/models, for llama.cpp and Radiance shapes."""
    if not isinstance(payload, dict):
        return None, None
    rows = payload.get("data") if isinstance(payload.get("data"), list) else (
        payload.get("models") if isinstance(payload.get("models"), list) else [])
    first = rows[0] if rows and isinstance(rows[0], dict) else {}
    model = first.get("id") or first.get("name") or first.get("model")
    meta = first.get("meta") if isinstance(first.get("meta"), dict) else {}
    context = meta.get("n_ctx") or first.get("max_model_len") or payload.get("context_length")
    if isinstance(context, bool) or not isinstance(context, int) or context <= 0:
        context = None
    if not isinstance(model, str) or not model.strip():
        model = None
    return (model.strip() if model else None), context


def _props_info(payload):
    """(model alias, context window, build) from a llama.cpp /props response."""
    if not isinstance(payload, dict):
        return None, None, ""
    alias = payload.get("model_alias")
    generation = payload.get("default_generation_settings")
    generation = generation if isinstance(generation, dict) else {}
    context = generation.get("n_ctx") or payload.get("n_ctx")
    if isinstance(context, bool) or not isinstance(context, int) or context <= 0:
        context = None
    build = ""
    info = payload.get("build_info")
    if isinstance(info, str) and info.strip():
        build = info.strip().split("-")[0]  # "b13368-7b923e60a" -> "b13368"
    return (alias.strip() if isinstance(alias, str) and alias.strip() else None), context, build


def _port_process(port):
    """pid/name/exe/command line of the process listening on a local port (Windows), or None."""
    if sys.platform != "win32" or not port:
        return None
    script = (
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8;"
        "$ErrorActionPreference='SilentlyContinue';"
        "$c = Get-NetTCPConnection -LocalPort %d -State Listen | Select-Object -First 1;"
        "if ($c) { $p = Get-CimInstance Win32_Process -Filter ('ProcessId=' + $c.OwningProcess);"
        "if ($p) { [pscustomobject]@{ pid=$p.ProcessId; name=$p.Name; exe=$p.ExecutablePath;"
        " command_line=$p.CommandLine } | ConvertTo-Json -Compress } }"
    ) % int(port)
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command", script], capture_output=True, timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return None
    text = result.stdout.decode("utf-8", "replace").strip()
    if not text:
        return None
    try:
        payload = json.loads(text)
    except ValueError:
        return None
    return payload if isinstance(payload, dict) else None


def split_command_line(command_line):
    """Tokens of a Windows command line, with the surrounding quotes removed."""
    return [token.strip('"') for token in re.findall(r'"[^"]*"|\S+', command_line or "")]


def build_from_path(path):
    """'b13368' from a path containing 'llama-b13368-...', or ''."""
    match = re.search(r"llama-b(\d+)", path or "", re.IGNORECASE)
    return "b" + match.group(1) if match else ""


def parse_launch_command(command_line, fallback_port=None):
    """Launch settings read from a llama-server command line.

    Flags that are absent keep DETECTED_DEFAULTS (the project's serve.ps1 values)
    and the probed port wins over --port because that is where the server answers.
    """
    tokens = split_command_line(command_line)
    server = dict(DETECTED_DEFAULTS)
    if tokens:
        server["build"] = build_from_path(tokens[0])
    values = {}
    positional = tokens[1:]
    value_flags = {
        "--port": "port", "--ctx-size": "ctx", "-c": "ctx", "--cache-type-k": "kv", "-ctk": "kv",
        "--n-cpu-moe": "cpu_moe", "--batch-size": "batch", "-b": "batch",
        "--ubatch-size": "ubatch", "-ub": "ubatch",
    }
    index = 0
    while index < len(positional):
        token = positional[index]
        option, value = (token.split("=", 1) + [None])[:2] if token.startswith("--") and "=" in token else (token, None)
        if option in value_flags:
            if value is None and index + 1 < len(positional):
                value = positional[index + 1]
                index += 1
            if value is not None:
                values[value_flags[option]] = value
        elif option == "--spec-type" and (value if value is not None else (
                positional[index + 1] if index + 1 < len(positional) else "")).lower().find("mtp") >= 0:
            server["mtp"] = True
            if value is None and index + 1 < len(positional):
                index += 1
        elif token in ("-v", "--verbose"):
            server["verbose"] = True
        index += 1
    for key in ("ctx", "port", "cpu_moe", "batch", "ubatch"):
        if key in values:
            try:
                server[key] = int(values[key])
            except (TypeError, ValueError):
                pass
    if fallback_port:
        server["port"] = int(fallback_port)
    if values.get("kv") in KV_TYPES:
        server["kv"] = values["kv"]
    return normalize_llama_server(server)


def detect_service(target="http://127.0.0.1:8080", timeout=3.0):
    """Build {'llama_server', 'remote'} sections from a running llama.cpp service."""
    details = probe_service(target, timeout)
    props_model, props_ctx, props_build = _props_info(details["props"])
    model, models_ctx = _models_info(details["models"])
    model = model or props_model
    if not model:
        raise DeckConfigError(tr("The service at %s did not report a model") % details["origin"])
    process = _port_process(details["port"])
    name = str(process.get("name") or "").lower() if isinstance(process, dict) else ""
    is_llama = "llama-server" in name
    command = str(process.get("command_line") or "") if is_llama else ""
    server = parse_launch_command(command, fallback_port=details["port"])
    if not server["build"]:
        server["build"] = (build_from_path(str(process.get("exe") or "")) if is_llama else "") or props_build
    server = normalize_llama_server(server)  # build may have been filled after parsing
    context = props_ctx or models_ctx
    if context:
        server["ctx"] = context
    remote = blank_profile()
    remote["base_url"] = details["origin"] + "/v1"
    remote["model"] = model
    return {"version": CONFIG_VERSION, "llama_server": server, "remote": normalize_profile(remote)}


# ---------------------------------------------------------------- command line

def _masked(config):
    copy = json.loads(json.dumps(config))
    remote = copy.get("remote")
    if isinstance(remote, dict) and remote.get("api_key"):
        remote["api_key"] = "***"
    return copy


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Read or write PyAgentDeck's project config (config/pyagentdeck.json).")
    parser.add_argument("--config", help="use this file instead of config/pyagentdeck.json")
    parser.add_argument("--detect", metavar="URL", help="read a running llama.cpp service and build the config from it")
    parser.add_argument("--write", action="store_true", help="with --detect: save the detected settings to the config file")
    parser.add_argument("--timeout", type=float, default=3.0, help="HTTP timeout for --detect in seconds")
    args = parser.parse_args(argv)
    if args.write and not args.detect:
        parser.error("--write needs --detect URL")
    path = args.config or default_config_path()
    try:
        if args.detect:
            detected = detect_service(args.detect, timeout=args.timeout)
            if args.write:
                saved = update_config(path, llama_server=detected["llama_server"], remote=detected["remote"])
                print(tr("Wrote project config: %s") % path)
                print(json.dumps(_masked(saved), ensure_ascii=False, indent=2))
            else:
                print(json.dumps(_masked(detected), ensure_ascii=False, indent=2))
            return 0
        config = load_config(path)
        if config is None:
            print(tr("No project config at %s") % path)
            return 0
        print(json.dumps(_masked(config), ensure_ascii=False, indent=2))
        return 0
    except DeckConfigError as err:
        print(str(err), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
