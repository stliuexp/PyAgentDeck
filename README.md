# PyAgentDeck

A small Windows desktop GUI (Tkinter) for a local [llama.cpp](https://github.com/ggml-org/llama.cpp) server: start and watch the server, and write its settings into OpenCode and Codex without editing config files by hand. The interface is in Chinese.

Three tabs:

| Tab | What it does |
|---|---|
| **llama.cpp 服务** | Starts and stops `llama-server` with a preset (1M / 512K / 256K / 128K context) or your own settings. Polls `/health` every 2 seconds and shows the state, model, context window, response time, process memory and free system memory. Shows the server's log. |
| **OpenCode** | Writes the server into `opencode.jsonc` (`providers.<id>` and the top-level `model`), or removes it. |
| **Codex** | Writes the server into a Codex profile file (`<profile>.config.toml`, used with `--profile <profile>`), or removes it. |

## Run it

Double-click `llama_tools.cmd`, or:

```
python gui\llama_tools.py
```

It needs Python 3.11 or newer (for `tomllib`) with Tkinter. It was tested on Windows 11 ARM64 with Python 3.12 and 3.13.

## What it expects next to it

- `serve.ps1` / `serve.cmd`: the scripts that start `llama-server`. The server tab asks `serve.ps1 -PrintCommand` for the executable and the arguments, so starting from the window runs exactly the same command as the command line.
- `llama-cuda\<build>\llama-server.exe`: the llama.cpp build. The build list in the window comes from these folders.
- `models\`: the model files, with their paths in `serve.ps1`.

The presets in `gui/llama_tools.py` (`PRESETS`) hold settings and GPU memory figures that were measured on one machine (an NVIDIA RTX Spark with a 33 GiB CUDA budget). Adjust them for your own setup. The default server address (`http://127.0.0.1:9931/v1`) and the default model name (`qwen4-35b-a3b`) are set in `gui/client_configs.py`.

## How the config files are edited

Only the entries for the local server are touched. Everything else in the file, including comments and layout, stays as it is. Before writing, the previous file is kept as a `.bak` copy. A file that does not parse is reported and left alone.

A server that was started from the window stops when the window closes.

## Tests

```
python -I -B -X utf8 scripts\test_llama_tools.py
```

The tests write to a temporary folder only. When a server is running on port 9931, a few extra live checks run.

## Layout

```
gui\
  llama_tools.py       the window and its three tabs
  client_configs.py    reading, writing and removing the OpenCode and Codex entries
  jsonc.py             in-place editing of JSONC files
  toml_edit.py         in-place editing of TOML files
scripts\test_llama_tools.py
serve.ps1, serve.cmd   start llama-server
llama_tools.cmd        starts the window
```

## License

MIT, see [LICENSE](LICENSE).
