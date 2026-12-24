# Remote service control (Radiance)

The **Remote service** tab separates two levels of control. Pick the right one before acting:

| Action | Effect | Channel | SSH required |
|---|---|---|---|
| Unload model / Load model (soft control) | Releases or reacquires VRAM; the Radiance process and port 8000 stay up | Radiance's built-in admin API | No |
| Stop container / Start container (hard control) | Stops or starts the entire `radiance-qwen4` container; port 8000 is unavailable while stopped | SSH plus fixed `status/start/stop` actions | Yes, dedicated public key |

After a soft unload the model is `cold`, but Radiance is still configured to load it on demand when the next inference request arrives. "Unload model" is therefore useful for freeing VRAM while idle, not for keeping a model off indefinitely. Use **Stop container** when it must stay stopped.

SSH and the remote helper script cannot power on a host that is already shut down. Starting a powered-off machine needs Wake-on-LAN, IPMI, or a switchable power supply.

## Radiance native admin API

The admin routes live at the API host's root, not under `/v1`. For example, if OpenCode/Codex use `http://server:8000/v1`, the fleet endpoint is `http://server:8000/admin/fleet`. A reverse-proxy prefix is also supported: `http://server/prefix/v1` maps to `http://server/prefix/admin/fleet`.

Every request carries the existing API key in the header: `Authorization: Bearer <key>`. The key is never placed in URLs, logs, or status text.

| Method and path | Purpose |
|---|---|
| `GET /admin/fleet` | Reads fleet state, model states, VRAM, load progress, and request queues |
| `POST /admin/models/{id}/load?wait=0` | Starts an asynchronous load and returns `202 {state: "loading"}` |
| `POST /admin/models/{id}/unload` | Unloads the model and releases VRAM; returns `200 {state: "cold"}`, or `202 {state: "unloading"}` while still stopping |

Model state mapping:

| `state` | UI meaning | Allowed actions |
|---|---|---|
| `resident` | Running | Unload model |
| `cold` | Model unloaded (VRAM released) | Load model |
| `parked` | Parked | Load model, Unload model |
| `loading` | Model is loading… | Unloading cancels the load |
| `closing` | Model is unloading… | Wait; do not submit another action |
| `failed` | Model load failed, with the server's error | Retry load |

Common errors appear directly in the tab: `401/403` means the API key is wrong or lacks admin permission; `404` means the address is wrong or the service does not expose Radiance admin routes; `409` preserves the server's conflict reason (for example a pinned model, a cancelled load, or a device fence); `503` shows the server's unavailability reason. Load and unload actions run on background threads without blocking the window; their buttons lock while an action is pending and unlock after a fresh state arrives.

### llama.cpp backend (read-only status)

If `GET /admin/fleet` returns `404` but `GET /props` with the same API key returns llama.cpp properties, the tab falls back to a read-only **Running (llama.cpp)** view. The detail line shows the model alias, context, slots, detected input modalities (`text`, `image`, `video`, `audio`), available reasoning levels, and build. Radiance-only load/unload and SSH container controls stay disabled because a llama.cpp server does not expose the Radiance fleet API and is supervised outside this tab (for example by systemd). A model-alias mismatch with the configured model is shown as a warning rather than silently accepted.

## Connection profile

After clicking **Save and connect**, settings are stored for the current Windows user in:

```text
%APPDATA%\PyAgentDeck\remote.json
```

Example fields (`api_key` is never stored in the repository or in examples):

```json
{
  "base_url": "http://192.0.2.10:8000/v1",
  "api_key": "<RADIANCE_API_KEY>",
  "model": "qwen4-35b-a3b",
  "ssh": {
    "enabled": true,
    "host": "192.0.2.10",
    "port": 22,
    "user": "stliu",
    "key_path": "C:\\Users\\<you>\\.ssh\\pyagentdeck_radiance",
    "known_hosts_path": "C:\\Users\\<you>\\.ssh\\known_hosts"
  }
}
```

If the file does not exist on first use, the tab reads the remote API address, key, and model ID from saved OpenCode or Codex settings as prefill values. Clicking **Save and connect** persists them in `remote.json`. The API key is stored as plain text in the OpenCode/Codex configs and `remote.json`; protect the Windows account and file permissions. The GUI and documentation only ever show a mask.

## Optional SSH hard container control

The remote side needs only one **non-daemon** fixed-action script. There is no custom daemon and no new listening port. Its only accepted inputs are `status`, `start`, and `stop`, operating on fixed paths and names:

- Compose file: `/srv/radiance/compose.yaml`
- Compose project: `radiance-qwen4`
- Service: `radiance`
- Container: `radiance-qwen4`

Prerequisites: Docker and the Compose plugin are installed, and the SSH user (in this deployment, `stliu`) can run `docker`, usually via the `docker` group. That user does not need passwordless sudo: the SSH connection calls Docker directly as that user, and sudo is needed only once to install the helper script.

### One-time setup

1. Generate a dedicated passphrase-less Ed25519 key for the current Windows user and tighten its NTFS ACL. Only the current user needs write access; the trusted SYSTEM/Administrators entries may remain. Do not commit the private key or share it.

   ```powershell
   ssh-keygen -t ed25519 -f "$env:USERPROFILE\.ssh\pyagentdeck_radiance" -N '""' -C pyagentdeck-radiance
   icacls "$env:USERPROFILE\.ssh\pyagentdeck_radiance" /inheritance:r /grant:r "$($env:USERNAME):(F)"
   ```

   If PowerShell has trouble passing the empty passphrase, run the same `ssh-keygen` through `cmd.exe` or a Python `subprocess` argument list.

2. Verify the host public key against a trusted fingerprint and add it to the current user's `known_hosts`. The verified ed25519 fingerprint for the 30.228 deployment is:

   `SHA256:mXr+eEEsQXE8DPCEm7nAo5+gFEi9OMGEn/0JqWBYwW4`

   Read the host key from the server console at `/etc/ssh/ssh_host_ed25519_key.pub` and check it with `ssh-keygen -lf`. Do not bypass `StrictHostKeyChecking=yes` when a host key does not match.

3. Install `remote/radiance-control.sh` as `/usr/local/sbin/pyagentdeck-radiance`, owned by root, mode `0755`. For example, from a machine that can log in and run sudo:

   ```sh
   scp remote/radiance-control.sh stliu@192.0.2.10:/tmp/radiance-control.sh
   ssh stliu@192.0.2.10
   sudo install -o root -g root -m 0755 /tmp/radiance-control.sh /usr/local/sbin/pyagentdeck-radiance
   rm /tmp/radiance-control.sh
   ```

4. Add exactly one line to `~/.ssh/authorized_keys` on the server, replacing `ssh-ed25519 ...` with the public key generated in step 1:

   ```text
   restrict,command="/usr/local/sbin/pyagentdeck-radiance" ssh-ed25519 AAAA... pyagentdeck-radiance
   ```

   `restrict` disables PTY, port forwarding, and agent forwarding; `command=` makes every client request go to the fixed script. The script validates `SSH_ORIGINAL_COMMAND` and allows only `/usr/local/sbin/pyagentdeck-radiance status|start|stop`; other actions return `{"ok":false,"error":"action not allowed"}`.

5. Verify the installed public key without printing any secrets:

   ```powershell
   ssh -i "$env:USERPROFILE\.ssh\pyagentdeck_radiance" -o BatchMode=yes -o StrictHostKeyChecking=yes -o IdentitiesOnly=yes stliu@192.0.2.10 "/usr/local/sbin/pyagentdeck-radiance status"
   ```

   The reply should look like `{"ok":true,"state":"running","health":"healthy","exit_code":0}`. Even if the key leaks, it can only start, stop, or inspect this fixed container; it cannot run arbitrary shell commands.

Temporary SSH login passwords are used only for the initial helper/public-key installation. PyAgentDeck does not store an SSH password; runtime control uses only the dedicated private key and the pinned host key.

## Status, failures, and recovery

- **API online, model `cold`**: The page shows "Model unloaded (VRAM released)" and no stale VRAM usage. The next inference request may load it on demand; this is expected soft-stop behavior.
- **API unreachable, SSH usable**: The page checks container state about every 5 seconds and distinguishes "Container stopped", "Container running, but API unreachable", "Container restarting", and "Container not found".
- **Hard stop followed by start**: Container state moves from `exited` to `running`; Radiance first reports `health: starting`, then the model becomes Running after its load completes (usually tens of seconds). Model buttons stay disabled until `/admin/fleet` reports the model state.
- **Missing private key, host-key mismatch, or public-key failure**: The page shows the specific reason and keeps container buttons disabled. Reinstall or verify the setup above; do not switch to saving passwords.
- **API-key rotation or leak**: Update Radiance, both client configs, and `remote.json`. This tool never writes the key to logs.
- **The page says the model was not found**: Compare the configured model ID with `/admin/fleet`. A virtual ID (an alias pool) cannot be an admin-action target; use the actual model ID.

## Test commands

```powershell
python -I -B -X utf8 scripts\test_remote_control.py
python -I -B -X utf8 scripts\test_remote_api.py
python -I -B -X utf8 scripts\test_llama_tools.py
python -I -B -X utf8 scripts\test_i18n.py
```

The remote-control tests use only a local fake HTTP server and mocked `subprocess.run` calls; they need no real SSH, keys, or external network. They cover admin-root derivation, all `/admin/fleet` states, load/unload `200/202/401/404/409/503`, VRAM/progress formatting, SSH arguments and fixed actions, private-key/host-key errors, status rendering, confirmations, button locking, and recovery.
