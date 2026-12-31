"""Real llama.cpp inference checks for the local Muse-Glimmer 1.5 deployment.

Starts the exact command produced by serve.ps1 for one local model profile
(muse-glimmer-bf16 or muse-glimmer-q8_0), waits for /health, runs a text chat
request and a real image question, records timings, then stops the server.

Usage:
  python -X utf8 PyAgentDeck\\scripts\\test_muse_glimmer.py --profile muse-glimmer-bf16 --ctx 32768 --kv q8_0
"""
import argparse
import base64
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)
WORKSPACE = os.path.dirname(PROJECT)
SERVE = os.path.join(PROJECT, "serve.ps1")
TEST_IMAGE = os.path.join(WORKSPACE, "downloads", "muse-vision-test.png")
RESULT_DIR = os.path.join(WORKSPACE, "logs", "muse-glimmer-tests")
ALIAS = "muse-glimmer-1.5-30b-abliterated"
MODEL_BYTES = 20137128320


def http_json(url, timeout=20, payload=None):
    if payload is None:
        request = urllib.request.Request(url)
    else:
        request = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"),
                                         headers={"Content-Type": "application/json; charset=utf-8"}, method="POST")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def print_command(args):
    base = ["powershell.exe", "-NoLogo", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", SERVE]
    result = subprocess.run(base + args + ["-PrintCommand"], capture_output=True, timeout=60)
    text = result.stdout.decode("utf-8", "replace").strip()
    if result.returncode != 0 or not text:
        raise RuntimeError("serve.ps1 -PrintCommand failed: " + result.stderr.decode("utf-8", "replace")[:2000])
    return json.loads(text.splitlines()[-1])


def tail(path, limit=16000):
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - limit))
            return fh.read().decode("utf-8", "replace")
    except OSError:
        return ""


def chat(messages, max_tokens):
    payload = {
        "model": ALIAS,
        "messages": messages,
        "temperature": 0.0,
        "top_k": 1,
        "top_p": 1.0,
        "max_tokens": max_tokens,
        "reasoning_effort": "low",
        "stream": False,
    }
    return http_json("http://127.0.0.1:%d/v1/chat/completions" % PORT, timeout=600, payload=payload)


def stop_process(proc, log):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=20)
    log.write(("server_exit_code=%r\n" % proc.poll()).encode("utf-8"))
    log.flush()


parser = argparse.ArgumentParser()
parser.add_argument("--profile", required=True, choices=["muse-glimmer-bf16", "muse-glimmer-q8_0"])
parser.add_argument("--ctx", type=int, default=32768)
parser.add_argument("--kv", default="q8_0")
parser.add_argument("--port", type=int, default=8091)
parser.add_argument("--verbose", action="store_true")
opts = parser.parse_args()
PORT = opts.port
os.makedirs(RESULT_DIR, exist_ok=True)
result_path = os.path.join(RESULT_DIR, "%s-ctx%d-%s.json" % (opts.profile, opts.ctx, time.strftime("%Y%m%d-%H%M%S")))
stdout_log = os.path.join(RESULT_DIR, "%s-ctx%d-%s.stdout.log" % (opts.profile, opts.ctx, time.strftime("%Y%m%d-%H%M%S")))
stderr_log = os.path.join(RESULT_DIR, "%s-ctx%d-%s.stderr.log" % (opts.profile, opts.ctx, time.strftime("%Y%m%d-%H%M%S")))

model_file = os.path.join(WORKSPACE, "models", "Muse-Glimmer-1.5-30B-Abliterated-GGUF", "Muse-Glimmer-1.5-30B-Abliterated-Q4_K_M.gguf")
if not os.path.exists(model_file):
    raise SystemExit("Muse base model missing: %s" % model_file)
if os.path.getsize(model_file) != MODEL_BYTES:
    raise SystemExit("Muse base model size mismatch: %d != %d" % (os.path.getsize(model_file), MODEL_BYTES))

cmd = print_command(["-ModelProfile", opts.profile, "-Build", "b13844", "-Ctx", str(opts.ctx), "-Port", str(PORT),
                     "-KvType", opts.kv, "-ListenAddress", "127.0.0.1"])
result = {"profile": opts.profile, "ctx": opts.ctx, "kv": opts.kv, "port": PORT, "command": cmd,
          "model_file": model_file, "test_image": TEST_IMAGE,
          "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
stdout_handle = open(stdout_log, "wb")
stderr_handle = open(stderr_log, "wb")
proc = subprocess.Popen([cmd["exe"], *cmd["args"]], cwd=PROJECT, stdout=stdout_handle, stderr=stderr_handle,
                        stdin=subprocess.DEVNULL)
print("STARTED pid=%d profile=%s ctx=%d kv=%s" % (proc.pid, opts.profile, opts.ctx, opts.kv), flush=True)
status = None
start = time.time()
try:
    while time.time() - start < 300:
        if proc.poll() is not None:
            raise RuntimeError("server exited during startup code=%r stderr_tail=%s" % (proc.poll(), tail(stderr_log, 6000)))
        try:
            status = http_json("http://127.0.0.1:%d/health" % PORT, timeout=2)
            if status.get("status") == "ok":
                break
        except (OSError, ValueError, urllib.error.URLError):
            pass
        time.sleep(1.0)
    else:
        raise RuntimeError("server not healthy after 300s; stderr=" + tail(stderr_log, 6000))
    result["health_after_seconds"] = round(time.time() - start, 2)
    result["health"] = status
    props = http_json("http://127.0.0.1:%d/props" % PORT, timeout=20)
    result["props"] = {
        "model_path": props.get("model_path"),
        "build_info": props.get("build_info"),
        "n_ctx": (props.get("default_generation_settings") or {}).get("n_ctx"),
        "modalities": props.get("modalities"),
        "total_slots": props.get("total_slots"),
    }
    models = http_json("http://127.0.0.1:%d/v1/models" % PORT, timeout=20)
    result["models"] = models
    print("HEALTHY after %.2fs model=%s" % (result["health_after_seconds"], models["data"][0].get("id")), flush=True)

    t0 = time.time()
    text_response = chat([{"role": "user", "content": "Reply with exactly: MUSE_TEXT_OK"}], 512)
    result["text"] = {"wall_seconds": round(time.time() - t0, 2), "response": text_response}
    text_message = text_response["choices"][0]["message"]
    text_content = (text_message.get("content") or "").strip()
    result["text_ok"] = "MUSE_TEXT_OK" in text_content
    print("TEXT_OK=%s content=%r wall=%.2fs" % (result["text_ok"], text_content[:300], result["text"]["wall_seconds"]), flush=True)

    with open(TEST_IMAGE, "rb") as fh:
        data_url = "data:image/png;base64," + base64.b64encode(fh.read()).decode("ascii")
    t0 = time.time()
    vision_response = chat([{"role": "user", "content": [
        {"type": "text", "text": "Read the black text at the bottom of the image. What is the four-digit number? Reply with only the digits."},
        {"type": "image_url", "image_url": {"url": data_url}},
    ]}], 512)
    result["vision"] = {"wall_seconds": round(time.time() - t0, 2), "response": vision_response}
    vision_content = (vision_response["choices"][0]["message"].get("content") or "").strip()
    result["vision_ok"] = "4821" in vision_content
    print("VISION_OK=%s content=%r wall=%.2fs" % (result["vision_ok"], vision_content[:300], result["vision"]["wall_seconds"]), flush=True)
    result["ok"] = bool(result["text_ok"] and result["vision_ok"])
finally:
    stop_process(proc, stderr_handle)
    stdout_handle.close()
    stderr_handle.close()
    result["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    with open(result_path, "w", encoding="utf-8") as fh:
        json.dump(result, fh, ensure_ascii=False, indent=2)
    print("RESULT %s ok=%r" % (result_path, result.get("ok")), flush=True)
if not result.get("ok"):
    raise SystemExit(1)
