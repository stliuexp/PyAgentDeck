"""Persistent connection settings for the remote-service tab."""
import json
import os
import subprocess
import sys
import urllib.parse

from client_configs import codex_default_path, opencode_default_path, read_codex, read_opencode
from i18n import tr


class ProfileError(Exception):
    """The remote-service profile cannot be read or written."""


def _ssh_defaults():
    home = os.path.expanduser("~")
    return {
        "enabled": False,
        "host": "",
        "port": 22,
        "user": "",
        "key_path": os.path.join(home, ".ssh", "pyagentdeck_radiance"),
        "known_hosts_path": os.path.join(home, ".ssh", "known_hosts"),
    }


def blank_profile():
    return {"base_url": "", "api_key": "", "model": "", "ssh": _ssh_defaults()}


def default_profile_path():
    override = os.environ.get("PYAGENTDECK_REMOTE_CONFIG")
    if override:
        return override
    if os.environ.get("APPDATA"):
        return os.path.join(os.environ["APPDATA"], "PyAgentDeck", "remote.json")
    return os.path.join(os.path.expanduser("~"), ".config", "pyagentdeck", "remote.json")


def normalize_profile(raw):
    """Return a copy with the known fields and types, preserving no unknown keys."""
    if not isinstance(raw, dict):
        raise ProfileError(tr("Remote service profile must be a JSON object"))
    profile = blank_profile()
    for key in ("base_url", "api_key", "model"):
        value = raw.get(key, "")
        profile[key] = value.strip() if isinstance(value, str) else ""
    ssh = raw.get("ssh")
    if isinstance(ssh, dict):
        for key in ("host", "user", "key_path", "known_hosts_path"):
            value = ssh.get(key)
            if isinstance(value, str) and value.strip():
                profile["ssh"][key] = value.strip()
        profile["ssh"]["enabled"] = bool(ssh.get("enabled", False))
        try:
            port = int(ssh.get("port", 22))
        except (TypeError, ValueError):
            raise ProfileError(tr("SSH port must be an integer from 1 to 65535")) from None
        if not 1 <= port <= 65535:
            raise ProfileError(tr("SSH port must be an integer from 1 to 65535"))
        profile["ssh"]["port"] = port
    return profile


def restrict_permissions(path):
    """Best-effort tight ACL on Windows, 0600 on POSIX."""
    try:
        if sys.platform != "win32":
            os.chmod(path, 0o600)
            return
        user = os.environ.get("USERNAME")
        if not user:
            return
        subprocess.run(["icacls", path, "/inheritance:r", "/grant:r", "%s:(F)" % user],
                       capture_output=True, timeout=8, check=False,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        pass


_restrict_permissions = restrict_permissions  # older name kept for callers


def load_profile(path=None):
    """The saved profile, or None if the file does not exist yet."""
    path = path or default_profile_path()
    try:
        with open(path, encoding="utf-8-sig") as fh:
            raw = json.load(fh)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as err:
        raise ProfileError(tr("Failed to read remote service profile: %s") % err) from None
    return normalize_profile(raw)


def save_profile(path, profile):
    """Validate and atomically save profile, without creating a backup copy of the key."""
    path = path or default_profile_path()
    profile = normalize_profile(profile)
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, exist_ok=True)
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(profile, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(tmp, path)
        restrict_permissions(path)
    except OSError as err:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        raise ProfileError(tr("Failed to save remote service profile: %s") % err) from None
    return profile


def _loopback(base):
    host = (urllib.parse.urlsplit(base).hostname or "").lower()
    return host in ("127.0.0.1", "localhost", "::1")


def seed_profile():
    """Prefill from an already configured remote OpenCode/Codex provider.

    It is only used when remote.json does not exist.  Prefer a non-loopback
    configuration and leave SSH disabled until the operator enables it.
    """
    profile = blank_profile()
    sources = ((opencode_default_path(), read_opencode), (codex_default_path(), read_codex))
    for path, reader in sources:
        try:
            found = reader(path)
        except Exception:  # noqa: BLE001 - a bad client config must not stop the new tab
            continue
        if not isinstance(found, dict) or not found.get("base"):
            continue
        if not profile["base_url"] and not _loopback(found["base"]):
            profile["base_url"] = found["base"]
            profile["api_key"] = found.get("api_key", "") or ""
            profile["model"] = found.get("model", "") or ""
    if profile["base_url"]:
        profile["ssh"]["host"] = urllib.parse.urlsplit(profile["base_url"]).hostname or ""
    return profile
