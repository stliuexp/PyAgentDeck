# 远程服务启停（Radiance）

“远程服务”页把远程模型的启停分成两层。先选对层级，再操作：

| 操作 | 实际效果 | 使用的通道 | 是否需要 SSH |
|---|---|---|---|
| 卸载模型 / 加载模型（软启停） | 释放或重新占用双卡显存；Radiance 进程和 8000 端口继续运行 | Radiance 自带管理 API | 不需要 |
| 停止容器 / 启动容器（硬启停） | `radiance-qwen4` 整个容器停止或启动；8000 端口在停止期间不可用 | SSH + 固定动作 `status/start/stop` | 需要专用公钥 |

软卸载后模型处于 `cold`，Radiance 仍按配置在**下一次推理请求**到来时自动加载。所以“卸载模型”适合空闲时释放显存，不能保证模型一直保持关闭；要保证保持停止，请“停止容器”。

SSH 和远端脚本都无法启动一台已经关机的主机。主机断电后的开机需要另配 Wake-on-LAN、IPMI 或可控电源。

## Radiance 原生管理 API

管理路由位于 API 地址的主机根路径下，不在 `/v1` 下。例如 OpenCode/Codex 使用的地址是 `http://server:8000/v1`，则管理地址是 `http://server:8000/admin/fleet`。地址带反向代理前缀时也支持，如 `http://server/prefix/v1` 对应 `http://server/prefix/admin/fleet`。

所有请求带现有 API Key：`Authorization: Bearer <key>`。Key 只放在请求头里，不放进 URL、日志或状态文本。

| 方法与路径 | 用途 |
|---|---|
| `GET /admin/fleet` | 读取 fleet 状态、模型状态、显存、加载进度、请求队列 |
| `POST /admin/models/{id}/load?wait=0` | 异步触发加载，返回 `202 {state: "loading"}` |
| `POST /admin/models/{id}/unload` | 卸载模型并释放显存；返回 `200 {state: "cold"}`，或 `202 {state: "unloading"}` 表示仍在停止 |

模型状态对应关系：

| `state` | 界面含义 | 可执行动作 |
|---|---|---|
| `resident` | 运行中 | 卸载模型 |
| `cold` | 模型已卸载（显存已释放） | 加载模型 |
| `parked` | 已停放 | 加载模型、卸载模型 |
| `loading` | 模型加载中… | 可取消加载并卸载 |
| `closing` | 模型卸载中… | 等待，不重复提交 |
| `failed` | 模型加载失败并按服务端错误说明 | 重试加载 |

常见错误已直接显示在页面上：`401/403` 是 API Key 不正确或没有管理权限；`404` 是地址不对或服务不支持 Radiance 管理接口；`409` 保留服务端的冲突原因（例如模型被 pin 住、加载被取消、设备 fence）；`503` 显示服务端返回的不可用原因。加载和卸载操作是后台线程，不会阻塞窗口；进行期间按钮会被锁定，完成后等一次新状态再解锁。

## 连接配置

点击“保存并连接”后，设置保存在当前 Windows 用户的：

```text
%APPDATA%\PyAgentDeck\remote.json
```

字段示例（`api_key` 不在仓库或示例中保存真实值）：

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

第一次使用且该文件不存在时，页面会从已保存的 OpenCode 或 Codex 配置中读取远程 API 地址、Key 和模型 ID 作为预填值；点“保存并连接”后才固定写入 `remote.json`。API Key 以明文保存在这两个位置（OpenCode/Codex 配置以及 `remote.json`），请保护当前用户的 Windows 账户和文件权限；界面和说明中只显示掩码。

## SSH 容器硬启停（可选）

远端只需要一个**非长驻**的固定动作脚本，不需要自定义守护进程，也不新增监听端口。它的输入只有 `status`、`start`、`stop`，操作固定的：

- Compose 文件：`/srv/radiance/compose.yaml`
- Compose 项目：`radiance-qwen4`
- 服务：`radiance`
- 容器：`radiance-qwen4`

前提是远端已安装 Docker 与 Compose 插件，且 SSH 用户（部署中为 `stliu`）有执行 `docker` 的权限（通常在 `docker` 组中）。不需要给该 SSH 用户无密码 sudo：容器操作由该用户直接调用 Docker，安装固定脚本时才需要一次 sudo。

### 一次性安装

1. 在当前 Windows 用户下生成专用无口令 Ed25519 密钥，并用 NTFS ACL 收紧为当前用户读写（仅保留 SYSTEM/Administrators 的受信任显式条目，不继承其他用户权限）：

   ```powershell
   ssh-keygen -t ed25519 -f "$env:USERPROFILE\.ssh\pyagentdeck_radiance" -N '""' -C pyagentdeck-radiance
   icacls "$env:USERPROFILE\.ssh\pyagentdeck_radiance" /inheritance:r /grant:r "$($env:USERNAME):(F)"
   ```

   如果 PowerShell 对空口令参数的传递有问题，可在 `cmd.exe` 或用 Python `subprocess` 参数数组调用同样的 `ssh-keygen`。不要把私钥提交到仓库或发给他人。

2. 把主机公钥核对后加入当前用户的 `known_hosts`，必须比对可信指纹。部署里已核对的 30.228 ed25519 指纹是：

   `SHA256:mXr+eEEsQXE8DPCEm7nAo5+gFEi9OMGEn/0JqWBYwW4`

   主机公钥可以从可信的服务器控制台读取 `/etc/ssh/ssh_host_ed25519_key.pub`，再用 `ssh-keygen -lf` 核对。不要因为主机密钥不匹配就绕过 `StrictHostKeyChecking=yes`。

3. 把 `remote/radiance-control.sh` 安装为 root 拥有、模式 `0755` 的 `/usr/local/sbin/pyagentdeck-radiance`。例如在能登录服务器并执行 sudo 的地方：

   ```sh
   scp remote/radiance-control.sh stliu@192.0.2.10:/tmp/radiance-control.sh
   ssh stliu@192.0.2.10
   sudo install -o root -g root -m 0755 /tmp/radiance-control.sh /usr/local/sbin/pyagentdeck-radiance
   rm /tmp/radiance-control.sh
   ```

4. 在远端 `~/.ssh/authorized_keys` 中只添加一行（用第 1 步生成的 `.pub` 内容替换 `ssh-ed25519 ...`）：

   ```text
   restrict,command="/usr/local/sbin/pyagentdeck-radiance" ssh-ed25519 AAAA... pyagentdeck-radiance
   ```

   `restrict` 关闭 pty、端口转发和 agent 转发；`command=` 让任何客户端请求都交给固定脚本处理。脚本校验 `SSH_ORIGINAL_COMMAND`，只允许 `/usr/local/sbin/pyagentdeck-radiance status|start|stop`；其他动作返回 `{"ok":false,"error":"action not allowed"}`。

5. 用安装的公钥验证状态，不输出任何密钥：

   ```powershell
   ssh -i "$env:USERPROFILE\.ssh\pyagentdeck_radiance" -o BatchMode=yes -o StrictHostKeyChecking=yes -o IdentitiesOnly=yes stliu@192.0.2.10 "/usr/local/sbin/pyagentdeck-radiance status"
   ```

   回复应是类似 `{"ok":true,"state":"running","health":"healthy","exit_code":0}` 的 JSON。即使公钥泄露，它也只能启动、停止或查看这个固定容器，不能执行任意 shell 命令。

临时 SSH 登录密码只用于最初安装固定脚本和公钥；PyAgentDeck 不保存 SSH 密码，运行期只使用专用私钥和已固定的主机密钥。

## 状态、失败与恢复

- **API 正常、模型 `cold`**：页面显示“模型已卸载”，显存释放；不显示旧占用。下一次推理请求由 Radiance 按需加载，这是软停的预期行为。
- **API 不可达、SSH 可用**：页面约每 5 秒查询一次容器状态，并区分“容器已停止”“容器运行中，但 API 不可达”“容器重启中”“容器不存在”。
- **硬停后启动**：容器状态从 `exited` 变 `running`，Radiance 先处于 `health: starting`，模型加载完成（约十几秒到几十秒）后恢复为 `运行中`。启动期间模型按钮禁用，直到 fleet 读到模型状态。
- **SSH 私钥缺失或主机密钥/公钥认证失败**：页面显示具体原因，容器按钮保持禁用；请按上方步骤重新安装/核对，不要改用保存密码。
- **API Key 泄露或更换**：在 Radiance 服务和两个客户端配置以及 `remote.json` 中同步更换；本工具不会把 Key 记录到日志。
- **页面显示模型不存在**：检查 `/admin/fleet` 中的模型 ID 是否与配置一致；虚拟 ID（别名池）不能直接作为管理动作的目标，应使用实际模型 ID。

## 测试

```powershell
python -I -B -X utf8 scripts\test_remote_control.py
python -I -B -X utf8 scripts\test_remote_api.py
python -I -B -X utf8 scripts\test_llama_tools.py
```

远程控制测试只用本机假 HTTP 服务和 mock 的 `subprocess.run`，不需要真实 SSH、密钥或外部网络；会覆盖管理根地址推导、`/admin/fleet` 各状态、加载/卸载的 `200/202/401/404/409/503`、上下文/显存/进度格式、SSH 参数和固定动作、私钥/主机校验错误、状态渲染、确认提示、按钮锁定和恢复。
