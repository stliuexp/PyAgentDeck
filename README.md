# PyAgentDeck

A small Windows desktop GUI (Tkinter) for managing a local [llama.cpp](https://github.com/ggml-org/llama.cpp) server and connecting OpenCode and Codex to local or remote OpenAI-compatible inference APIs without editing config files by hand. The interface is available in English and Simplified Chinese.

Four tabs:

| Tab | What it does |
|---|---|
| **llama.cpp server** | Starts and stops `llama-server`. Choose a **Model** first, then one of that model's **Preset** entries (1M / 512K / 256K / 128K or local hardware presets), then adjust Build, context and other settings if needed. Polls `/health` every 2 seconds and shows the state, model, context window, response time, process memory and free system memory. Shows the server's log. |
| **Remote service** | Loads or unloads a model through Radiance's `/admin/fleet` and `/admin/models/:id/:action` API. With an optional restricted SSH key it can also start or stop the Radiance Docker container. |
| **OpenCode** | Writes the server into `opencode.jsonc` (`providers.<id>` and the top-level `model`) with an optional Bearer API key, or removes it. |
| **Codex** | Writes the server into a Codex profile file (`<profile>.config.toml`, used with `--profile <profile>`), or removes it. It stores an optional bearer token in the profile and turns off the OpenAI-hosted `web_search` tool, which an OpenAI-compatible server may not provide. |

## Run it

Double-click `llama_tools.cmd`, or:

```
python gui\llama_tools.py
```

It needs Python 3.11 or newer (for `tomllib`) with Tkinter. It was tested on Windows 11 with Python 3.13 against OpenCode 2.6.4 and Codex CLI 0.179.0.

## Language

On startup the interface follows the operating-system UI language: Chinese locales use Simplified Chinese, and all other languages fall back to English. Use the language selector in the top bar to switch manually between **System default**, **English**, and **简体中文**; the change applies immediately without restarting. The preference is stored as `language` (`system`, `en`, or `zh_CN`) in `%APPDATA%\PyAgentDeck\settings.json`. Selecting **System default** returns to following the OS.

## Project config (`config\pyagentdeck.json`)

When the window starts it reads `config\pyagentdeck.json` from the project folder, if the file exists, and fills both connection tabs before the first status check, so a fresh download that is given this file can start without retyping anything. A banner under the language selector shows which config file was loaded (or why it could not be read; the window still opens with defaults).

| Section | Filled into | Notes |
| --- | --- | --- |
| `llama_server` | **llama.cpp server** tab | `build`, `ctx`, `kv`, `mtp`, `cpu_moe`, `batch`, `ubatch`, `verbose`, `port`, and optional `profile`. `profile` is the model profile id from `config\models.json`; it is omitted for the default Qwen4 profile. A successful **Start** writes the launch settings back to this section; **Save to config** saves them without starting. A saved llama.cpp build that is not in `llama-cuda\` stays selectable (so the preview and port still work), but **Start** refuses it with a message unless the profile uses another engine (the local Strata profile uses `strata-hip`). |
| `remote` | **Remote service** tab | Same shape as the per-user remote profile: `base_url`, `api_key`, `model`, `ssh` (`enabled`, `host`, `port`, `user`, `key_path`, `known_hosts_path`). A complete section takes precedence over `%APPDATA%\PyAgentDeck\remote.json` and connects immediately; **Save and connect** updates both the project config and the per-user profile. |

The file may hold an API key and machine-specific paths, so it is **ignored by git**; only `config\pyagentdeck.example.json` (the template, with an empty key) is tracked. Keep your real `config\pyagentdeck.json` out of commits. Copy the example and edit it, or create only the section you need:

```json
{
  "remote": {
    "base_url": "http://192.168.30.228:8000/v1",
    "api_key": "your-key-or-empty",
    "model": "qwen4-35b-a3b"
  }
}
```

Missing keys in `llama_server` take this project's defaults (the 128K preset, port 9931). Without a `remote` section the per-user profile, the OpenCode/Codex seed and the blank form work as before. `PYAGENTDECK_CONFIG` overrides the file path for tests.

To fill the file from a llama.cpp service that is already running (local or LAN):

```
python gui\deck_config.py --detect http://127.0.0.1:8080 --write
```

It reads `/props` and `/v1/models` for the model alias, context window and build, and on Windows also the launch command of the `llama-server` process that owns the port (port, context, KV cache type, MTP, batch/ubatch, CPU expert layers, verbose). It writes `llama_server` and a `remote` section pointing at `http://127.0.0.1:8080/v1`. Without `--write` it only prints what it found. `python gui\deck_config.py` prints the current file with the API key masked. When the launch command does not state a batch size, detection records this project's `serve.ps1` values (4096 / 2048).

## What it expects next to it

Only the **llama.cpp server** tab needs the files below. The **Remote service**, OpenCode and Codex tabs work without a local build and can point at a remote server.

- `serve.ps1` / `serve.cmd`: the scripts that start `llama-server`. The server tab asks `serve.ps1 -PrintCommand` for the executable and the arguments, so starting from the window runs exactly the same command as the command line.
- `llama-cuda\<build>\llama-server.exe`: the llama.cpp build. The build list in the window comes from these folders.
- `models\`: the model files, with their paths in `serve.ps1`.

The presets in `gui/llama_tools.py` (`PRESETS`) hold settings and GPU memory figures that were measured on one machine. They are grouped by model in `MODELS`/`MODEL_ORDER`: the model selector at the top of the server tab shows only the presets belonging to the chosen model, and its default preset is applied on a model change. A preset may set `model`, `profile` and `build` in addition to the launch fields.

`config\models.json` is the non-secret model catalog used by `serve.ps1 -ModelProfile <id>`. Each runnable profile records its model/mmproj paths (relative to the folder that contains `PyAgentDeck`), build folder, API alias, family and source revision/hashes. `serve.ps1` uses family-specific flags: Qwen4 keeps the original MoE/MTP settings; `muse-glimmer` uses the Muse vision projector with Flash Attention and `--jinja`; `family: "strata"` is not GGUF and is delegated to `scripts/strata_service.py`, which supervises the official Strata Terminal (`strata launch`). The Strata profile uses the product's `strata launch --stop` in Stop and does not pretend to be a llama.cpp build. Entries with `available: false` are intentionally not offered as presets. Keep `config\pyagentdeck.json` local because it may contain API keys.

The default server address (`http://127.0.0.1:9931/v1`) and the default model name (`qwen4-35b-a3b`) are set in `gui/client_configs.py`.

## Remote API servers

The OpenCode and Codex tabs work with a LAN or remote OpenAI-compatible server such as Radiance or llama.cpp. Enter its address (normally ending in `/v1`) and API Key, then use **Test connection** or **Fetch from service** to query `/models` and read the model ID and context window. The base address is normalized to end in `/v1`.

The **Remote service** tab has the same read-from-link ability directly beside its **API / admin URL** entry: **Fetch model info** reads `/models` from the pasted address, fills the **Model ID** chooser with every returned model, and shows each context window. Besides the normal `/v1` base and links copied from `/v1/models`, `/v1/chat/completions` or `/v1/responses`, it accepts Radiance management links such as `/admin`, `/admin/fleet`, `/props`, `/health`, `/admin/models/<id>/load` (with an optional reverse-proxy prefix). The link is normalized back to its `/v1` base; an API Key is sent as `Authorization: Bearer` when filled. If `/v1/models` is unavailable, the reader falls back to Radiance's `/admin/fleet` and fills the chooser from its model rows (using a returned context field when present). Fetching only reads and fills the form — nothing is saved until **Save and connect**.

The context reader accepts llama.cpp's `data[].meta.n_ctx`, Radiance's `data[].max_model_len`, and a top-level `context_length`. For a protected API, the connection checks send `Authorization: Bearer <API Key>`.

### What gets written

- **OpenCode**: `providers.<provider>.settings.baseURL` and `settings.apiKey`, the model under `providers.<provider>.models`, and the top-level `model`. A remote provider is loaded back into the tab as well: the default model's provider is preferred, then local servers, then the first provider with a `baseURL`. Both string (`provider/model`) and v2 object (`providerID`/`model`/`variant`) default models are recognized; saving preserves an object, its variant, input modalities such as image/video, reasoning capabilities, settings, and variants. For a reasoning-capable model that supports `none`/`minimal`, disabling thinking selects that effort/variant instead of writing a conflicting `enable_thinking: false`; models without a supported off switch (for example Muse-Glimmer's `low/medium/high/xhigh`) are refused without rewriting the file. Removing a provider also removes a default model object that referenced it.
- **Codex**: the top-level `model`, `model_provider`, `model_context_window` and `model_auto_compact_token_limit`, plus `[model_providers.<provider>]` with `base_url` and `experimental_bearer_token`. `web_search = "disabled"` is added because Radiance serves function tools but not Codex's OpenAI-hosted `web_search` tool.
- Leaving **API Key** blank keeps the provider keyless and removes a previously saved key from that provider entry. The key is stored as plain text in the user's config files; it is masked in the GUI file preview.

For example, an OpenAI-compatible server at `http://llm.example.test:8000/v1` with model `qwen4-35b-a3b` can be configured from both tabs. After saving the Codex tab, run that profile with:

```powershell
codex --profile qwen4-local
```

An OpenCode configuration written by the tool uses the v2 `providers` schema (`package: "@opencode/ai/providers/openai-compatible"` and `settings.baseURL`), as supported by OpenCode 2.6.4. Codex may warn that a custom model ID is missing from its bundled model catalog and that fallback metadata is being used; the connection still works, and the profile sets the context window and auto-compact limit explicitly.

With no local `llama-cuda` build present, the window opens on the **Remote service** tab; OpenCode and Codex remain one click away.

### Remote model and container control

The **Remote service** tab uses Radiance's native admin API for soft start/stop: `POST /admin/models/:id/load?wait=0` loads a model and `POST /admin/models/:id/unload` releases its VRAM. `GET /admin/fleet` supplies the model state, load progress, memory and queue counts polled by the window. No SSH or remote daemon is needed for this path. The **Fetch model info** button reads the public `/models` of any OpenAI-compatible service (not only Radiance) before saving the connection.

When `/admin/fleet` returns 404 but llama.cpp's `GET /props` is available, the same tab shows a read-only **Running (llama.cpp)** status with the model alias, context, slots, input modalities, reasoning levels, and build. Radiance-only load/unload and SSH container buttons stay disabled for that backend. For example, a Muse-Glimmer 1.5 30B llama.cpp Vulkan server reports `muse-glimmer-1.5-30b`, context `131072`, text/image/video inputs, and `low/medium/high/xhigh` reasoning.

Unloading a model leaves the Radiance container and HTTP service running; the next inference request may load the model again on demand. To keep the service hard-stopped, enable the tab's optional SSH container control. It sends only `status`, `start` or `stop` over a dedicated key restricted by a remote forced command; there is no new listening port. See [docs/REMOTE_CONTROL.md](docs/REMOTE_CONTROL.md) for the two levels, the restricted key setup and troubleshooting.

## How the config files are edited

Only the entries for the selected service and provider are touched. Everything else in the file, including comments and layout, stays as it is. Before writing, the previous file is kept as a `.bak` copy. A file that does not parse is reported and left alone. Clearing a saved API key removes the corresponding `apiKey` or `experimental_bearer_token` field, and removing a Codex provider also removes the top-level model settings and generated `web_search` setting.

A server that was started from the window stops when the window closes.

## Tests

```
python -I -B -X utf8 scripts\test_llama_tools.py
python -I -B -X utf8 scripts\test_remote_api.py
python -I -B -X utf8 scripts\test_remote_control.py
python -I -B -X utf8 scripts\test_i18n.py
python -I -B -X utf8 scripts\test_deck_config.py
```

The tests write to a temporary folder only. When a server is running on port 9931, a few extra live checks run. The remote API test uses a throwaway local HTTP server and dummy key to cover Bearer authentication, `max_model_len` context reading, API-key masking, remote provider readback, token removal, and the Codex profile settings. The remote control test uses a fake Radiance admin API and mocked SSH subprocess calls to cover model states, load/unload responses, SSH restrictions and the control-button rules. The i18n test covers OS-language detection, saved preference, complete catalogs, placeholder parity, and live switching between English and Chinese. The deck config test covers validation, section-preserving updates, launch-command parsing, detection against a fake llama.cpp service, the CLI, and the window starting from a project config (including precedence over the per-user profile and a broken file). Local `llama-cuda` checks are skipped when no build is present.

## Layout

```
gui\
  llama_tools.py       the window and its four tabs
  client_configs.py    reading, writing and removing the OpenCode and Codex entries
  jsonc.py             in-place editing of JSONC files
  toml_edit.py         in-place editing of TOML files
  radiance_admin.py    Radiance /admin/fleet and model load/unload client
  radiance_ssh.py      restricted SSH container actions
  remote_profile.py    %APPDATA%\PyAgentDeck\remote.json settings
  deck_config.py       config\pyagentdeck.json reader/writer and llama.cpp service detection
  i18n.py              runtime language selection and widget retranslation
  i18n_data.py         English -> Simplified Chinese catalog
scripts\test_llama_tools.py
scripts\test_remote_api.py
scripts\test_remote_control.py
scripts\test_i18n.py
scripts\test_deck_config.py
config\pyagentdeck.example.json   tracked template; pyagentdeck.json next to it is local-only
remote\radiance-control.sh   fixed remote SSH action script (not a daemon)
docs\REMOTE_CONTROL.md       setup, API, states and troubleshooting
serve.ps1, serve.cmd   start llama-server
llama_tools.cmd        starts the window
```

## License

MIT, see [LICENSE](LICENSE).
