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
            raise SshError("SSH 主机名或 IP 不合法", kind="invalid")
        if not USER_RE.fullmatch(self.user):
            raise SshError("SSH 用户名不合法", kind="invalid")
        try:
            self.port = int(self.port)
        except (TypeError, ValueError):
            raise SshError("SSH 端口必须是 1 到 65535 的整数", kind="invalid") from None
        if not 1 <= self.port <= 65535:
            raise SshError("SSH 端口必须是 1 到 65535 的整数", kind="invalid")
        if not os.path.isfile(self.key_path):
            raise SshError("找不到 SSH 私钥文件：%s" % self.key_path, kind="config")
        if not os.path.isfile(self.known_hosts_path):
            raise SshError("找不到 known_hosts 文件：%s" % self.known_hosts_path, kind="config")

    def _ssh_exe(self):
        exe = shutil.which("ssh")
        if not exe:
            candidate = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "OpenSSH", "ssh.exe")
            if os.path.isfile(candidate):
                return candidate
        if not exe:
            raise SshError("找不到 OpenSSH 客户端 ssh.exe", kind="config")
        return exe

    def command(self, action):
        if action not in SSH_ACTIONS:
            raise SshError("不支持的 SSH 容器动作：%s" % action, kind="invalid")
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
            return SshError("SSH 主机密钥校验失败；请核对 known_hosts 中的 30.228 指纹", kind="hostkey")
        if "permission denied" in lowered or "no supported authentication methods" in lowered:
            return SshError("SSH 公钥认证失败；请检查专用密钥和远端 authorized_keys", kind="auth")
        if any(marker in lowered for marker in (
                "could not resolve hostname", "connection refused", "timed out", "connection closed by",
                "network is unreachable", "no route to host", "connection reset")):
            return SshError("SSH 无法连接目标主机：%s" % text[:240], kind="network")
        return SshError("SSH 容器动作失败：%s" % (text[:240] or "没有详细信息"), kind="error")

    def run(self, action, timeout):
        try:
            argv = self.command(action)
        except SshError:
            raise
        try:
            done = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                  timeout=timeout, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except FileNotFoundError:
            raise SshError("找不到 OpenSSH 客户端 ssh.exe", kind="config") from None
        except subprocess.TimeoutExpired:
            raise SshError("SSH 容器动作超时（%s）" % action, kind="timeout") from None
        except OSError as err:
            raise SshError("无法运行 ssh.exe：%s" % err, kind="error") from None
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
                raise SshError("远端容器脚本失败：%s" % detail[:240], kind="remote")
            if stderr:
                raise SshError("SSH 容器动作失败：%s" % stderr[:240], kind="error")
            raise SshError("远端容器脚本失败：%s" % (detail[:240] or "退出代码 %d" % done.returncode), kind="remote")
        if not isinstance(payload, dict):
            raise SshError("远端控制脚本返回的不是 JSON", kind="invalid")
        if not payload.get("ok"):
            raise SshError(str(payload.get("error") or "远端控制脚本拒绝了动作")[:240], kind="remote")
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
