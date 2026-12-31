"""What the entries for the local llama.cpp server look like in OpenCode's and Codex's config files.

OpenCode keeps them in providers.<id> of a JSONC file.  Codex keeps them in a TOML file: the
top-level model, model_provider, model_context_window and model_auto_compact_token_limit, and
the table [model_providers.<id>] with name and base_url.
"""
import json
import os
import re
import urllib.parse
import urllib.request

from i18n import tr
from jsonc import ConfigError, Doc
from toml_edit import TomlDoc

LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")
BARE_KEY = re.compile(r"[A-Za-z0-9_-]+")
OPENCODE_PACKAGE = "@opencode/ai/providers/openai-compatible"

OPENCODE_DEFAULTS = {
    "base": "http://127.0.0.1:9931/v1",
    "api_key": "",
    "provider": "llamacpp",
    "model": "qwen4-35b-a3b",
    "name": "Qwen4 35B A3B (local llama.cpp)",
    "context": 1048576,
    "output": 8192,
    "no_think": True,
    "default": True,
}
CODEX_DEFAULTS = {
    "base": "http://127.0.0.1:9931/v1",
    "api_key": "",
    "provider": "llamacpp",
    "model": "qwen4-35b-a3b",
    "name": "llama.cpp (Qwen4 local)",
    "context": 1048576,
    "compact": 800000,
    "profile": "qwen4-local",
}
CODEX_LIMITS = ("model_context_window", "model_auto_compact_token_limit")


def normalize_base(url):
    """OpenAI-compatible clients call <base>/chat/completions and <base>/responses, so /v1 belongs in it."""
    parts = urllib.parse.urlsplit(url.strip())
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ConfigError(tr("API address must start with http://, for example http://127.0.0.1:9931/v1"))
    path = parts.path.rstrip("/")
    # Accept a link copied straight from a browser or an OpenAI SDK: the
    # /v1/models, /v1/chat/completions and /v1/responses endpoints all live
    # below the API base.  Store that base, so callers can append /models
    # themselves without producing .../v1/models/v1 or a doubled suffix.
    for endpoint in ("/chat/completions", "/responses", "/models", "/admin/fleet", "/props", "/health"):
        if path.endswith(endpoint):
            path = path[:-len(endpoint)]
            break
    # Radiance's admin routes live beside /v1, not below it.  A management
    # link such as http://host:8000/admin/fleet or /prefix/admin/models/...
    # therefore maps to the API base http://host:8000/v1 or /prefix/v1.
    if path.endswith("/admin"):
        path = path[:-len("/admin")]
    elif "/admin/" in path:
        path = path.split("/admin/", 1)[0]
    if not path.endswith("/v1"):
        path += "/v1"
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def check_ids(provider, model):
    """provider and model become one `provider/model` name, so neither may hold a slash or spaces."""
    for label, value in (("provider ID", provider), (tr("Model ID"), model)):
        if not value or "/" in value or value.split() != [value]:
            raise ConfigError(tr("%s cannot be empty or contain slashes or spaces") % label)
    if not BARE_KEY.fullmatch(provider):
        raise ConfigError(tr("provider ID may contain only letters, digits, underscores and hyphens (Codex uses it as a table name)"))


def query_service(base, timeout=3.0, api_key=""):
    """(model ids, {model id: context window}) as <base>/models reports them."""
    request = urllib.request.Request(base.rstrip("/") + "/models")
    if api_key:
        request.add_header("Authorization", "Bearer " + api_key.strip())
    with urllib.request.urlopen(request, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))["data"]
    context = {}
    for model in data:
        meta = model.get("meta") if isinstance(model.get("meta"), dict) else {}
        # llama.cpp puts n_ctx in meta; Radiance reports max_model_len at the top level.
        window = meta.get("n_ctx") or model.get("max_model_len") or model.get("context_length")
        if window:
            context[model["id"]] = int(window)
    return [m["id"] for m in data], context


def save_text(text, path):
    """Keeps the previous file as .bak, then replaces it in one step."""
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, exist_ok=True)
    if os.path.exists(path):
        with open(path, "rb") as src, open(path + ".bak", "wb") as dst:
            dst.write(src.read())
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)
    os.replace(tmp, path)


def _mapping(value, key):
    """value[key] when that is a dict, else an empty dict."""
    item = value.get(key) if isinstance(value, dict) else None
    return item if isinstance(item, dict) else {}


def _model_reference(value):
    """(providerID, model, variant) for OpenCode's string or object default model."""
    if isinstance(value, str) and "/" in value:
        provider, model = value.split("/", 1)
        return provider, model, None
    if isinstance(value, dict) and isinstance(value.get("providerID"), str) \
            and isinstance(value.get("model"), str):
        variant = value.get("variant")
        return value["providerID"], value["model"], variant if isinstance(variant, str) else None
    return None


def _same_model(value, provider, model):
    reference = _model_reference(value)
    return bool(reference and reference[:2] == (provider, model))


def _is_local(base):
    return (urllib.parse.urlsplit(base).hostname or "") in LOCAL_HOSTS


# ---------------------------------------------------------------- OpenCode

def opencode_default_path():
    folder = os.path.join(os.path.expanduser("~"), ".config", "opencode")
    for name in ("opencode.jsonc", "opencode.json"):
        if os.path.exists(os.path.join(folder, name)):
            return os.path.join(folder, name)
    return os.path.join(folder, "opencode.jsonc")


def read_opencode(path):
    """What the file says about a usable OpenAI-compatible provider, or None if there is none.
    When there are several, the default model's provider and local servers come first."""
    doc = Doc.load(path)
    providers = _mapping(doc.plain(), "providers")
    default = doc.get(("model",))
    reference = _model_reference(default)

    def first_match(order):
        for pid in order:
            entry = providers.get(pid)
            if isinstance(entry, dict) and _mapping(entry, "settings").get("baseURL"):
                return pid, entry
        return None, None

    wanted = reference[0] if reference else None
    order = ([wanted] if wanted in providers else []) + [
        pid for pid, entry in providers.items()
        if _is_local(_mapping(entry, "settings").get("baseURL", ""))
    ] + list(providers)
    pid, entry = first_match(order)
    if pid is None:
        return None
    models = _mapping(entry, "models")
    mid = reference[1] if reference and reference[0] == pid and reference[1] in models \
        else next(iter(models), OPENCODE_DEFAULTS["model"])
    model = models.get(mid) if isinstance(models.get(mid), dict) else {}
    limit = _mapping(model, "limit")
    thinking = _mapping(_mapping(model, "body"), "chat_template_kwargs").get("enable_thinking", True)
    effort = _mapping(model, "settings").get("reasoningEffort")
    no_think = thinking is False or (isinstance(effort, str) and effort.strip().lower() in ("none", "minimal"))
    return {
        "base": _mapping(entry, "settings").get("baseURL", ""),
        "api_key": _mapping(entry, "settings").get("apiKey", "") or "",
        "provider": pid,
        "model": mid,
        "name": model.get("name", OPENCODE_DEFAULTS["name"]),
        "context": limit.get("context", OPENCODE_DEFAULTS["context"]),
        "output": limit.get("output", OPENCODE_DEFAULTS["output"]),
        "no_think": no_think,
        "default": bool(reference and reference[:2] == (pid, mid)),
    }


def write_opencode(path, cfg):
    """Writes or updates providers.<cfg["provider"]> and the default model line."""
    cfg = dict(cfg, base=normalize_base(cfg["base"]))
    check_ids(cfg["provider"], cfg["model"])
    doc = Doc.load(path)
    pid, mid = cfg["provider"], cfg["model"]
    old = doc.get(("providers", pid))
    if old is not None and not isinstance(old, dict):
        raise ConfigError(tr("providers.%s in the configuration is not an object; fix it manually first") % pid)
    old = old or {}
    models = dict(old["models"]) if isinstance(old.get("models"), dict) else {}
    model = dict(models[mid]) if isinstance(models.get(mid), dict) else {}
    capabilities = dict(model.get("capabilities")) if isinstance(model.get("capabilities"), dict) else {}
    existing_input = capabilities.get("input")
    input_modalities = existing_input if isinstance(existing_input, list) and existing_input and all(
        isinstance(item, str) for item in existing_input) else ["text", "image"]
    capabilities.update({"tools": True, "input": list(input_modalities), "output": ["text"]})
    model_settings = dict(model.get("settings")) if isinstance(model.get("settings"), dict) else {}
    variants = model.get("variants") if isinstance(model.get("variants"), list) else []
    variant_ids = {item.get("id") for item in variants if isinstance(item, dict)}
    reasoning = bool(variants or capabilities.get("reasoning") not in (None, False)
                     or "reasoningEffort" in model_settings)
    reasoning_spec = capabilities.get("reasoning")
    supported_efforts = [item.strip().lower() for item in reasoning_spec.get("effort", [])
                         if isinstance(item, str)] if isinstance(reasoning_spec, dict) else []
    model.update({
        "name": cfg["name"],
        "capabilities": capabilities,
        "limit": {"context": cfg["context"], "output": cfg["output"]},
    })
    default_value = doc.get(("model",))
    default_is_ours = isinstance(default_value, dict) and _same_model(default_value, pid, mid)
    if default_is_ours:
        default_value = dict(default_value)

    def choose_variant(good, fallback):
        if not default_is_ours:
            return
        if good in variant_ids:
            default_value["variant"] = good
        elif fallback:
            default_value.pop("variant", None)

    if cfg["no_think"]:
        if reasoning:
            if supported_efforts and not ({"none", "minimal"} & set(supported_efforts)):
                raise ConfigError(tr("This model does not support disabling thinking; choose one of its reasoning variants instead."))
            # OpenCode injects a reasoning effort for these models, and Radiance's Qwen4
            # template rejects that together with enable_thinking=false. Use the supported
            # "none" effort (and matching variant) instead of writing the conflicting body.
            model_settings["reasoningEffort"] = "none"
            choose_variant("none", True)
            body = dict(model["body"]) if isinstance(model.get("body"), dict) else {}
            template = dict(body.get("chat_template_kwargs")) if isinstance(body.get("chat_template_kwargs"), dict) else {}
            template.pop("enable_thinking", None)
            if template:
                body["chat_template_kwargs"] = template
            else:
                body.pop("chat_template_kwargs", None)
            if body:
                model["body"] = body
            else:
                model.pop("body", None)
        else:
            model["body"] = {"chat_template_kwargs": {"enable_thinking": False}}
    else:
        model.pop("body", None)
        if reasoning and model_settings.get("reasoningEffort") in ("none", "minimal"):
            target = next((item for item in supported_efforts if item not in ("none", "minimal")), "low")
            model_settings["reasoningEffort"] = target
            choose_variant(target, True)
    if model_settings:
        model["settings"] = model_settings
    else:
        model.pop("settings", None)
    models[mid] = model
    entry = dict(old)
    settings = dict(_mapping(old, "settings"), baseURL=cfg["base"])
    api_key = cfg.get("api_key", "").strip()
    if api_key:
        settings["apiKey"] = api_key
    else:
        settings.pop("apiKey", None)
    entry.update({
        "name": old.get("name", cfg["name"]),
        "package": OPENCODE_PACKAGE,
        "settings": settings,
        "models": models,
    })
    doc.set(("providers", pid), entry)
    ref = "%s/%s" % (pid, mid)
    if cfg["default"]:
        original = doc.get(("model",))
        if not (isinstance(original, dict) and _same_model(original, pid, mid)):
            doc.set(("model",), ref)
        elif default_value != original:
            doc.set(("model",), default_value)
    elif _same_model(doc.get(("model",)), pid, mid):
        doc.delete(("model",))
    save_text(doc.text, path)


def remove_opencode(path, provider, model):
    """Removes that model; the provider and the providers block go once nothing is left in them."""
    doc = Doc.load(path)
    if doc.get(("providers", provider, "models", model)) is None:
        return False
    doc.delete(("providers", provider, "models", model))
    if not doc.get(("providers", provider, "models")):
        doc.delete(("providers", provider))
    if not doc.get(("providers",)):
        doc.delete(("providers",))
    if _same_model(doc.get(("model",)), provider, model):
        doc.delete(("model",))
    save_text(doc.text, path)
    return True


# ---------------------------------------------------------------- Codex

def codex_default_path():
    return os.path.join(os.path.expanduser("~"), ".codex", CODEX_DEFAULTS["profile"] + ".config.toml")


def codex_profile(path):
    """The --profile name of a profile file: qwen4-local for qwen4-local.config.toml."""
    name = os.path.basename(path)
    return name[:-len(".config.toml")] if name.endswith(".config.toml") else ""


def read_codex(path):
    """What the file says about our OpenAI-compatible provider, or None if there is none.
    The provider model_provider names and local servers come first."""
    doc = TomlDoc.load(path)
    providers = doc.get(("model_providers",))
    providers = providers if isinstance(providers, dict) else {}
    ours = doc.get(("model_provider",))

    def first_match(order):
        for pid in order:
            entry = providers.get(pid)
            if isinstance(entry, dict) and entry.get("base_url"):
                return pid, entry
        return None, None

    order = ([ours] if isinstance(ours, str) and ours in providers else []) + [
        pid for pid, entry in providers.items()
        if isinstance(entry, dict) and _is_local(entry.get("base_url", ""))
    ] + list(providers)
    pid, entry = first_match(order)
    if pid is None:
        return None
    return {
        "base": entry.get("base_url", ""),
        "api_key": entry.get("experimental_bearer_token", "") or "",
        "provider": pid,
        "name": entry.get("name", CODEX_DEFAULTS["name"]),
        "model": doc.get(("model",)) if ours == pid and doc.get(("model",)) else CODEX_DEFAULTS["model"],
        "context": doc.get(("model_context_window",)) if ours == pid else CODEX_DEFAULTS["context"],
        "compact": doc.get(("model_auto_compact_token_limit",)) if ours == pid else CODEX_DEFAULTS["compact"],
    }


def write_codex(path, cfg):
    """Writes or updates [model_providers.<cfg["provider"]>] and the top-level model keys."""
    cfg = dict(cfg, base=normalize_base(cfg["base"]))
    check_ids(cfg["provider"], cfg["model"])
    try:
        context, compact = int(cfg["context"]), int(cfg["compact"])
    except ValueError:
        raise ConfigError(tr("Context window and auto-compact limit must be integers"))
    if context <= 0 or compact <= 0 or compact >= context:
        raise ConfigError(tr("Context window and auto-compact limit must be positive integers, with the limit below the context window"))
    doc = TomlDoc.load(path)
    doc.set_key("model", cfg["model"])
    doc.set_key("model_provider", cfg["provider"])
    doc.set_key("model_context_window", context)
    doc.set_key("model_auto_compact_token_limit", compact)
    # Codex advertises its hosted web_search tool by default. Radiance serves
    # function tools, not that OpenAI-hosted tool, so disable it in this profile.
    doc.set_key("web_search", "disabled")
    table = {"name": cfg["name"], "base_url": cfg["base"]}
    api_key = cfg.get("api_key", "").strip()
    if api_key:
        table["experimental_bearer_token"] = api_key
    doc.set_table("model_providers." + cfg["provider"], table)
    table_name = "model_providers." + cfg["provider"]
    if not api_key and doc.get((*table_name.split("."), "experimental_bearer_token")):
        doc.delete_table_key(table_name, "experimental_bearer_token")
    save_text(doc.text, path)


def remove_codex(path, provider):
    """Removes the provider's table and, when they point at it, the top-level model keys.
    A profile file that is empty afterwards is deleted; config.toml never is."""
    check_ids(provider, "x")
    doc = TomlDoc.load(path)
    changed = False
    if doc.get(("model_providers", provider)) is not None:
        doc.delete_table("model_providers." + provider)
        changed = True
    if doc.get(("model_provider",)) == provider:
        changed = doc.delete_key("model_provider") or changed
        if doc.get(("model",)) is not None:
            changed = doc.delete_key("model") or changed
        for key in CODEX_LIMITS:
            changed = doc.delete_key(key) or changed
        if doc.get(("web_search",)) == "disabled":
            changed = doc.delete_key("web_search") or changed
    if not changed:
        return False
    if doc.plain() or os.path.basename(path) == "config.toml":
        save_text(doc.text, path)
    elif os.path.exists(path):
        os.remove(path)
    return True
