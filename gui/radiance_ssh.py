"""Restricted-command SSH helper for the Radiance Docker container.

Only three fixed actions are sent.  The remote authorized_keys entry is
expected to use a forced command backed by remote/radiance-control.sh; no
password or shell command from the GUI is ever passed to ssh.
"""
import json
import os
import re
import shutil
import subprocess

from i18n import tr

SSH_ACTIONS = ("status", "start", "stop")
REMOTE_SCRIPT = "/usr/local/sbin/pyagentdeck-radiance"
HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")
USER_RE = re.compile(r"^[A-Za-z0-9._-]+$")


class SshError(Exception):
    """The SSH control action failed or was refused."""

    def __init__(self, message, kind="error"):
        super().__init__(message)
        self.kind = kind


class SshDockerController:
    def __init__(self, settings):
        settings = settings if isinstance(settings, dict) else {}
        self.host = str(settings.get("host", "") or "").strip()
        self.user = str(settings.get("user", "") or "").strip()
        self.port = settings.get("port", 22)
        self.key_path = os.path.expandvars(os.path.expanduser(str(settings.get("key_path", "") or "")))
        self.known_hosts_path = os.path.expandvars(
            os.path.expanduser(str(settings.get("known_hosts_path", "") or "")))

    def validate(self):
        if not HOST_RE.fullmatch(self.host):
            raise SshError(tr("SSH host name or IP is invalid"), kind="invalid")
        if not USER_RE.fullmatch(self.user):
            raise SshError(tr("SSH user name is invalid"), kind="invalid")
        try:
            self.port = int(self.port)
        except (TypeError, ValueError):
            raise SshError(tr("SSH port must be an integer from 1 to 65535"), kind="invalid") from None
        if not 1 <= self.port <= 65535:
            raise SshError(tr("SSH port must be an integer from 1 to 65535"), kind="invalid")
        if not os.path.isfile(self.key_path):
            raise SshError(tr("SSH private key file not found: %s") % self.key_path, kind="config")
        if not os.path.isfile(self.known_hosts_path):
            raise SshError(tr("known_hosts file not found: %s") % self.known_hosts_path, kind="config")

    def _ssh_exe(self):
        exe = shutil.which("ssh")
        if not exe:
            candidate = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "OpenSSH", "ssh.exe")
            if os.path.isfile(candidate):
                return candidate
        if not exe:
            raise SshError(tr("OpenSSH client ssh.exe not found"), kind="config")
        return exe

    def command(self, action):
        if action not in SSH_ACTIONS:
            raise SshError(tr("Unsupported SSH container action: %s") % action, kind="invalid")
        self.validate()
        return [
            self._ssh_exe(),
            "-o", "BatchMode=yes",
            "-o", "IdentitiesOnly=yes",
            "-o", "PreferredAuthentications=publickey",
            "-o", "PasswordAuthentication=no",
            "-o", "KbdInteractiveAuthentication=no",
            "-o", "StrictHostKeyChecking=yes",
            "-o", "UserKnownHostsFile=" + self.known_hosts_path,
            "-o", "ConnectTimeout=5",
            "-o", "LogLevel=ERROR",
            "-i", self.key_path,
            "-p", str(self.port),
            "%s@%s" % (self.user, self.host),
            "%s %s" % (REMOTE_SCRIPT, action),
        ]

    def _ssh_error(self, text):
        lowered = text.lower()
        if "host key verification failed" in lowered or "remote host identification has changed" in lowered:
            return SshError(tr("SSH host key verification failed; check the pinned 30.228 fingerprint in known_hosts"), kind="hostkey")
        if "permission denied" in lowered or "no supported authentication methods" in lowered:
            return SshError(tr("SSH public-key authentication failed; check the dedicated key and remote authorized_keys"), kind="auth")
        if any(marker in lowered for marker in (
                "could not resolve hostname", "connection refused", "timed out", "connection closed by",
                "network is unreachable", "no route to host", "connection reset")):
            return SshError(tr("SSH could not connect to the host: %s") % text[:240], kind="network")
        return SshError(tr("SSH container action failed: %s") % (text[:240] or tr("no details")), kind="error")

    def run(self, action, timeout):
        try:
            argv = self.command(action)
        except SshError:
            raise
        try:
            done = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                  timeout=timeout, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except FileNotFoundError:
            raise SshError(tr("OpenSSH client ssh.exe not found"), kind="config") from None
        except subprocess.TimeoutExpired:
            raise SshError(tr("SSH container action timed out (%s)") % action, kind="timeout") from None
        except OSError as err:
            raise SshError(tr("Cannot run ssh.exe: %s") % err, kind="error") from None
        stdout = (done.stdout or "").strip()
        stderr = (done.stderr or "").strip()
        payload = None
        for line in reversed(stdout.splitlines()):
            try:
                payload = json.loads(line)
                break
            except ValueError:
                continue
        if done.returncode != 0:
            detail = ""
            if isinstance(payload, dict) and payload.get("error"):
                detail = str(payload["error"])
            detail = detail or stderr or stdout
            diagnostic = (stderr or stdout).lower()
            if any(marker in diagnostic for marker in (
                    "host key verification failed", "remote host identification has changed", "permission denied",
                    "no supported authentication methods", "could not resolve hostname", "connection refused",
                    "timed out", "connection closed by", "network is unreachable", "no route to host",
                    "connection reset")):
                raise self._ssh_error(stderr or stdout)
            if isinstance(payload, dict) and payload.get("error"):
                raise SshError(tr("Remote container script failed: %s") % detail[:240], kind="remote")
            if stderr:
                raise SshError(tr("SSH container action failed: %s") % stderr[:240], kind="error")
            raise SshError(tr("Remote container script failed: %s") % (detail[:240] or tr("exit code %d") % done.returncode), kind="remote")
        if not isinstance(payload, dict):
            raise SshError(tr("Remote control script did not return JSON"), kind="invalid")
        if not payload.get("ok"):
            raise SshError(str(payload.get("error") or tr("Remote control script rejected the action"))[:240], kind="remote")
        return payload

    def status(self, timeout=8):
        return self.run("status", timeout)

    def start(self, timeout=180):
        return self.run("start", timeout)

    def stop(self, timeout=180):
        return self.run("stop", timeout)


def ssh_available(settings):
    """(True, '') when settings point at an existing key, else (False, reason)."""
    try:
        controller = SshDockerController(settings)
        controller.validate()
        return True, ""
    except SshError as err:
        return False, str(err)
