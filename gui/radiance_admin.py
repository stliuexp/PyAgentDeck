"""Small client for Radiance's built-in fleet admin API.

The data-plane address normally ends in /v1, while the admin routes live at
the same origin under /admin/.  This module also keeps the error mapping and
display helpers free of Tk so they can be tested against a fake HTTP server.
"""
import json
import socket
import urllib.error
import urllib.parse
import urllib.request

from i18n import tr

STATE_LABELS = {
    "resident": "Running",
    "cold": "Model unloaded (VRAM released)",
    "parked": "Model parked",
    "loading": "Model is loading…",
    "closing": "Model is unloading…",
    "failed": "Model load failed",
}
PHASE_LABELS = {"preparing": "Preparing", "reading": "Reading weights", "starting": "Starting engine"}


class RadianceError(Exception):
    """An admin API request that could not be completed."""

    def __init__(self, message, status=None, kind="error"):
        super().__init__(message)
        self.status = status
        self.kind = kind


def admin_base(base):
    """The origin/prefix that carries /admin routes, derived from the API base."""
    parts = urllib.parse.urlsplit((base or "").strip())
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise RadianceError(tr("API address must start with http:// or https://"), kind="invalid")
    path = parts.path.rstrip("/")
    if path.endswith("/v1"):
        path = path[:-3]
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def human_bytes(value):
    """A compact IEC size for status text."""
    try:
        value = float(value)
    except (TypeError, ValueError):
        return "—"
    if value <= 0:
        return "0 B"
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return ("%d %s" % (value, unit)) if unit == "B" else ("%.1f %s" % (value, unit))
        value /= 1024.0
    return "—"


def find_model(fleet, model_id):
    """The fleet row for model_id, or None."""
    for row in (fleet.get("models") if isinstance(fleet, dict) else None) or []:
        if isinstance(row, dict) and row.get("id") == model_id:
            return row
    return None


def model_detail(row, fleet=None):
    """One line describing a fleet row for the GUI."""
    if not isinstance(row, dict):
        return ""
    parts = []
    state = row.get("state") or "?"
    if state == "failed":
        err = row.get("error_code") or row.get("error")
        if err:
            parts.append(tr("Error: %s") % err)
    progress = row.get("load_progress")
    if isinstance(progress, dict) and state == "loading":
        phase = progress.get("phase")
        text = tr(PHASE_LABELS.get(phase, str(phase or "Loading")))
        read, total = progress.get("read_bytes"), progress.get("total_bytes")
        if isinstance(read, (int, float)) and isinstance(total, (int, float)) and total > 0:
            text += tr(" %.0f%% (%s / %s)") % (min(100.0, read * 100.0 / total), human_bytes(read), human_bytes(total))
        parts.append(text)
    by_card = row.get("vram_bytes_by_card")
    if isinstance(by_card, dict) and by_card:
        parts.append(tr("VRAM ") + " / ".join(
            tr("GPU %s %s") % (card, human_bytes(value)) for card, value in sorted(by_card.items())))
    elif state == "cold":
        parts.append(tr("VRAM released"))
    elif state not in ("parked", "failed") and isinstance(row.get("charge_bytes_per_card"), (int, float)) \
            and row.get("charge_bytes_per_card") > 0:
        parts.append(tr("Per-GPU VRAM quota %s") % human_bytes(row["charge_bytes_per_card"]))
    if all(isinstance(row.get(k), int) for k in ("in_flight", "waiting")):
        parts.append(tr("Requests running %d · waiting %d") % (row["in_flight"], row["waiting"]))
    if isinstance(fleet, dict):
        meta = []
        if fleet.get("version"):
            meta.append("Radiance %s" % fleet["version"])
        uptime = fleet.get("uptime_s")
        if isinstance(uptime, (int, float)) and uptime >= 0:
            seconds = int(uptime)
            days, seconds = divmod(seconds, 86400)
            hours, seconds = divmod(seconds, 3600)
            minutes = seconds // 60
            units = []
            if days:
                units.append(tr("%d day" if days == 1 else "%d days") % days)
            if hours:
                units.append(tr("%d hour" if hours == 1 else "%d hours") % hours)
            if minutes or not units:
                units.append(tr("%d minute" if minutes == 1 else "%d minutes") % minutes)
            span = " ".join(units)
            meta.append(tr("Up ") + span)
        if meta:
            parts.append(" · ".join(meta))
    return " · ".join(parts)


def llama_props_detail(props):
    """One line for llama.cpp's /props, used when Radiance's fleet API is absent."""
    if not isinstance(props, dict):
        return ""
    parts = []
    alias = props.get("model_alias") or props.get("model_path")
    if alias:
        parts.append(tr("Model %s") % alias)
    generation = props.get("default_generation_settings")
    generation = generation if isinstance(generation, dict) else {}
    context = generation.get("n_ctx") or props.get("n_ctx")
    if context:
        parts.append(tr("Context: %s") % context)
    if props.get("total_slots"):
        parts.append(tr("Slots: %s") % props["total_slots"])
    modalities = props.get("modalities")
    if isinstance(modalities, dict):
        inputs = ["text"]
        if modalities.get("vision") or modalities.get("image"):
            inputs.append("image")
        if modalities.get("video"):
            inputs.append("video")
        if modalities.get("audio"):
            inputs.append("audio")
        if inputs:
            parts.append(tr("Inputs: %s") % ", ".join(inputs))
    caps = props.get("chat_template_caps")
    efforts = caps.get("reasoning_effort_levels") if isinstance(caps, dict) else None
    if isinstance(efforts, list) and efforts:
        parts.append(tr("Reasoning: %s") % ", ".join(str(level) for level in efforts))
    if props.get("build_info"):
        parts.append("llama.cpp %s" % props["build_info"])
    return " · ".join(parts)


def _detail_from_response(raw, fallback):
    text = raw.decode("utf-8", "replace").strip() if isinstance(raw, bytes) else str(raw or "").strip()
    if not text:
        return fallback
    try:
        payload = json.loads(text)
    except ValueError:
        return text[:300]
    err = payload.get("error") if isinstance(payload, dict) else None
    if isinstance(err, dict):
        detail = err.get("message") or err.get("detail") or err.get("code")
    elif isinstance(err, str):
        detail = err
    elif isinstance(payload, dict):
        detail = payload.get("message") or payload.get("detail") or payload.get("error")
    else:
        detail = None
    return str(detail).strip()[:300] if detail else text[:300]


class RadianceClient:
    """Calls /admin/fleet and /admin/models/:id/:action on a Radiance server."""

    def __init__(self, base, api_key="", timeout=3.0, action_timeout=300.0):
        self.root = admin_base(base)
        self.api_key = (api_key or "").strip()
        self.timeout = timeout
        self.action_timeout = action_timeout

    def _request(self, method, path, timeout):
        url = self.root + path
        request = urllib.request.Request(url, data=b"" if method == "POST" else None, method=method)
        if self.api_key:
            request.add_header("Authorization", "Bearer " + self.api_key)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                status = response.status
                raw = response.read(4 * 1024 * 1024)
        except urllib.error.HTTPError as err:
            try:
                raw = err.read(65536)
            except OSError:
                raw = b""
            detail = _detail_from_response(raw, "HTTP %d" % err.code)
            if err.code in (401, 403):
                raise RadianceError(tr("Wrong API Key or no admin permission (HTTP %d)") % err.code,
                                    status=err.code, kind="auth") from None
            if err.code == 404:
                raise RadianceError(tr("Admin endpoint or model not found (HTTP 404): %s") % detail,
                                    status=404, kind="not_found") from None
            if err.code == 409:
                raise RadianceError(tr("Operation conflict: %s") % detail, status=409, kind="conflict") from None
            if err.code == 503:
                raise RadianceError(tr("Service temporarily unavailable: %s") % detail, status=503, kind="unavailable") from None
            raise RadianceError(tr("Admin endpoint returned HTTP %d: %s") % (err.code, detail),
                                status=err.code, kind="http") from None
        except (socket.timeout, TimeoutError):
            raise RadianceError(tr("Admin API request timed out"), kind="timeout") from None
        except urllib.error.URLError as err:
            if isinstance(err.reason, (socket.timeout, TimeoutError)):
                raise RadianceError(tr("Admin API request timed out"), kind="timeout") from None
            raise RadianceError(tr("Cannot connect to admin API: %s") % err.reason, kind="network") from None
        except OSError as err:
            raise RadianceError(tr("Cannot connect to admin API: %s") % err, kind="network") from None
        if status not in (200, 202):
            raise RadianceError(tr("Admin endpoint returned unexpected HTTP %d") % status,
                                status=status, kind="http")
        if not raw:
            return {}
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise RadianceError(tr("Admin API returned invalid JSON"), kind="invalid") from None
        if not isinstance(payload, dict):
            raise RadianceError(tr("Admin API returned a non-object JSON value"), kind="invalid")
        return payload

    def fleet(self):
        payload = self._request("GET", "/admin/fleet", self.timeout)
        if not isinstance(payload.get("models"), list):
            raise RadianceError(tr("Response was not Radiance /admin/fleet"), kind="invalid")
        return payload

    def props(self):
        payload = self._request("GET", "/props", self.timeout)
        if not any(key in payload for key in ("model_alias", "model_path", "default_generation_settings")):
            raise RadianceError(tr("Response was not llama.cpp /props"), kind="invalid")
        return payload

    def load_model(self, model):
        model = (model or "").strip()
        if not model:
            raise RadianceError(tr("Model ID cannot be empty"), kind="invalid")
        path = "/admin/models/%s/load?wait=0" % urllib.parse.quote(model, safe="")
        return self._request("POST", path, self.timeout)

    def unload_model(self, model):
        model = (model or "").strip()
        if not model:
            raise RadianceError(tr("Model ID cannot be empty"), kind="invalid")
        path = "/admin/models/%s/unload" % urllib.parse.quote(model, safe="")
        return self._request("POST", path, self.action_timeout)
