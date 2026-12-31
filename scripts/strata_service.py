"""Foreground supervisor for a Strata launch owned by PyAgentDeck.

PyAgentDeck starts and watches one process.  The official ``strata launch
--no-tui`` command starts a background runtime and returns, so the GUI would
otherwise think the service had exited.  This small supervisor keeps the
process born by PyAgentDeck alive while the Strata runtime answers /health.
Stopping is done by ServerTab through ``strata launch --stop`` before it ends
this process.
"""
import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request


def log(message):
    print("[strata] " + message, flush=True)


def health_ok(port):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open("http://127.0.0.1:%d/health" % port, timeout=3) as response:
            if response.status != 200:
                return False
            data = json.loads(response.read().decode("utf-8", "replace"))
            return bool(data.get("loaded")) and data.get("status") == "ok"
    except (OSError, ValueError, urllib.error.URLError):
        return False


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--terminal", required=True)
    parser.add_argument("--model-path", required=True)
    parser.add_argument("--context", type=int, required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--access", choices=("local", "lan"), default="local")
    parser.add_argument("--data-dir", required=True)
    parser.add_argument("--components-dir", required=True)
    parser.add_argument("--mtp", choices=("on", "off"), default="on")
    parser.add_argument("--vision", choices=("on", "off"), default="on")
    parser.add_argument("--gpu", default="0")
    parser.add_argument("--custom-label", default="Qwen4-35B-A3B-Ultra")
    args = parser.parse_args()

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
        sys.stderr.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    except (AttributeError, ValueError):
        pass

    env = os.environ.copy()
    env["STRATA_DATA_DIR"] = args.data_dir
    env["STRATA_COMPONENTS_DIR"] = args.components_dir
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"

    command = [
        args.terminal, "launch",
        "--model-path", args.model_path,
        "--custom-label", args.custom_label,
        "--context", str(args.context),
        "--port", str(args.port),
        "--access", args.access,
        "--gpu", args.gpu,
        "--vision", args.vision,
        "--mtp", args.mtp,
        "--no-api-key",
        "--no-tui", "--yes",
    ]
    log("launching: " + " ".join('"%s"' % part if " " in part else part for part in command))
    try:
        result = subprocess.run(command, env=env)
    except OSError as err:
        log("could not run the Strata terminal: %s" % err)
        return 2
    if result.returncode != 0:
        log("strata launch exited with code %d" % result.returncode)
        return result.returncode

    # strata launch has detached the runtime. Keep the process the GUI owns
    # alive for as long as the service is actually answering.
    missing = 0
    while True:
        time.sleep(5)
        if health_ok(args.port):
            missing = 0
        else:
            missing += 1
            if missing >= 3:
                log("the Strata service on port %d stopped answering /health; supervisor exiting" % args.port)
                return 1


if __name__ == "__main__":
    raise SystemExit(main())
