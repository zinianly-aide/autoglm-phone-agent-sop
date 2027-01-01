# OpenClaw + AutoGLM Phone Agent 搭建 SOP

## 概述

搭建 OpenClaw → AutoGLM Phone Agent → 真实手机（ADB）架构，实现通过自然语言控制手机 UI 操作。

## 架构图

```
OpenClaw (调度中心)
    ↓ HTTP POST /tasks（异步任务 API）
AutoGLM Service (FastAPI, 127.0.0.1:9001)
    ↓ python main.py
llama-server (VLM, 127.0.0.1:8081)
    ↓ ADB commands
Android Device (ADB, ANDROID_SERIAL 指定)
```

## 强制技术约束

1. ❌ 禁止使用 Ollama 作为 Phone-VLM（仅允许 llama.cpp）
2. ✅ 必须加载 AutoGLM-Phone-9B + 对应量化等级的 mmproj
3. ✅ llama-server 仅监听 127.0.0.1
4. ✅ AutoGLM 必须被封装为 HTTP 服务（异步任务 API：POST /tasks）
5. ❌ OpenClaw 不允许直接调用 adb

## 环境配置

- **OS**: macOS
- **Python**: 3.11
- **模型目录**: ~/models/autoglm
- **代码目录**: ~/code
- **llama-server 端口**: 8081
- **AutoGLM Service 端口**: 9001
- **模型量化**: Q4_K_M
- **模型名**: autoglm-phone-9b

---

## Step 1：安装依赖

```bash
# 安装 android-platform-tools（adb）
brew install android-platform-tools

# 安装 python@3.11
brew install python@3.11

# 安装 llama.cpp（包含 llama-server）
brew install llama.cpp

# 验证安装
adb version          # 应显示 1.0.41+
python3.11 --version # 应显示 3.11.14+
llama-server --version  # 应显示 7880+
```

---

## Step 2：准备模型

确保以下文件存在于 `~/models/autoglm`：

```
~/models/autoglm/
├── AutoGLM-Phone-9B-Q4_K_M.gguf      # 主模型 (~5.7G)
└── AutoGLM-Phone-9B-mmproj.gguf      # mmproj 模型 (~1.7G)
```

> 下载：主模型与 mmproj 约 7.4G，下载本身可能需要较长时间，建议提前下载。
> 官方仓库：https://github.com/zai-org/Open-AutoGLM （模型链接见其 README）

---

## Step 3：启动 llama-server（VLM）

```bash
cd ~/models/autoglm

llama-server \
  --model AutoGLM-Phone-9B-Q4_K_M.gguf \
  --mmproj AutoGLM-Phone-9B-mmproj.gguf \
  --ctx-size 16384 \
  --host 127.0.0.1 \
  --port 8081 \
  --alias autoglm-phone-9b
```

> 注意：不要使用 `--log-format` 参数（某些版本不支持）

### 验证

```bash
curl http://127.0.0.1:8081/v1/models
```

应返回包含 `autoglm-phone-9b` 的模型列表。

---

## Step 4：部署 Open-AutoGLM

```bash
cd ~/code

# Clone 仓库（如已存在则跳过）
git clone https://github.com/zai-org/Open-AutoGLM.git
cd Open-AutoGLM

# 创建 Python 3.11 venv
python3.11 -m venv venv

# 安装依赖
./venv/bin/pip install -e .

# 安装 httpx SOCKS 支持（重要！）
./venv/bin/pip install 'httpx[socks]'
```

---

## Step 5：启动 AutoGLM HTTP Service（本仓库自带）

本仓库根目录的 `autoglm_service.py` 就是服务本体，不要再手工粘贴旧版代码。
它提供异步任务 API：提交立即返回 task_id，可查状态、可取消、单设备串行排队；
旧的同步 `/run` 仍保留兼容。

配置全部走环境变量（都有默认值）：

| 变量 | 默认 | 说明 |
|---|---|---|
| `ANDROID_SERIAL` | 空（adb 默认设备） | 手机序列号或 `IP:端口`，如 `192.168.1.15:41937` |
| `AUTOGLM_HOME` | `~/code/Open-AutoGLM` | Open-AutoGLM 目录 |
| `AUTOGLM_BASE_URL` | `http://127.0.0.1:8081/v1` | llama-server 地址 |
| `AUTOGLM_MODEL` | `autoglm-phone-9b` | 模型名 |
| `AUTOGLM_TIMEOUT` | `300` | 单任务超时秒数 |
| `AUTOGLM_SERVICE_PORT` | `9001` | 服务端口 |
| `AUTOGLM_API_TOKEN` | 空（不鉴权） | 设置后请求需带 `X-API-Token` 头 |

先把本仓库克隆到固定位置（服务脚本不在 Open-AutoGLM 目录里，后面用绝对路径引用它），再用 Step 4 的 venv 安装服务依赖：

```bash
git clone https://github.com/zinianly-aide/autoglm-phone-agent-sop.git ~/code/autoglm-phone-agent-sop
~/code/Open-AutoGLM/venv/bin/pip install fastapi uvicorn
```

接口：

- `POST /tasks` 提交任务，返回 `202` 和 task_id
- `GET /tasks/{task_id}` 查询状态（queued/running/succeeded/failed/cancelled/timed_out）
- `POST /tasks/{task_id}/cancel` 取消任务
- `POST /run` 旧同步接口（兼容保留）
- `GET /health` 健康检查

---

## Step 6：启动 AutoGLM Service

解释器用 Open-AutoGLM 的 venv，脚本用本仓库的绝对路径，在任意目录执行都可以：

```bash
ANDROID_SERIAL=<你的手机序列号或IP:端口> ~/code/Open-AutoGLM/venv/bin/python ~/code/autoglm-phone-agent-sop/autoglm_service.py
```

### 验证

```bash
# 健康检查
curl http://127.0.0.1:9001/health

# 访问 API 文档
open http://127.0.0.1:9001/docs
```

---

## Step 7：ADB 验证

```bash
# 查看连接的设备
adb devices -l

# 应显示类似：
# List of devices attached
# <序列号或IP:端口>     device product:... model:...
```

如果设备显示 `unauthorized`，需要在手机上点击"允许 USB 调试"。

---

## Step 8：端到端验证

```bash
# 提交任务，拿到 task_id
curl -X POST http://127.0.0.1:9001/tasks \
  -H "Content-Type: application/json" \
  -d '{"instruction": "回到桌面并打开系统设置"}'

# 查询状态（替换为上一步返回的 task_id）
curl http://127.0.0.1:9001/tasks/<task_id>
```

### 成功标准

- 任务状态变为 `succeeded`
- 手机界面发生真实变化（打开设置应用）

---

## 最终服务配置

### llama-server
- **base_url**: http://127.0.0.1:8081/v1
- **model**: autoglm-phone-9b

### AutoGLM Service
- **endpoint**: POST http://127.0.0.1:9001/tasks
- **body**:
  ```json
  {
    "instruction": "自然语言手机操作"
  }
  ```

---

## OpenClaw Tool 定义（建议）

`POST /tasks` 是异步的：它只返回 `202` 和 `task_id`（状态 `queued`），
**不代表任务已完成**。必须再用 `phone_agent_status` 轮询
`GET /tasks/{task_id}`，直到状态进入终态
（`succeeded` / `failed` / `cancelled` / `timed_out`），才能拿到最终结果、失败原因和日志尾部。
其中 `timed_out` 是执行超过 `AUTOGLM_TIMEOUT`（默认 300 秒）时服务端设置的终态，
轮询时漏掉它会无限循环。
只看提交确认就当成功，会漏掉执行失败。

```yaml
tool_name: phone_agent
description: "提交自然语言手机 UI 操作任务（异步，返回 task_id，需再轮询 phone_agent_status 到终态）"
parameters:
  instruction:
    type: string
    description: "自然语言指令，如：打开微信、回到桌面、切换到设置等"
execution:
  method: POST
  url: http://127.0.0.1:9001/tasks
  body_template: |
    {"instruction": "{{instruction}}"}
rules:
  - 所有涉及手机 UI 的任务必须调用该 tool
  - 禁止直接使用 adb 命令
  - 提交后必须用 phone_agent_status 轮询到终态，不得把 queued/running 当作完成
```

配套的状态查询工具：

```yaml
tool_name: phone_agent_status
description: "查询 phone_agent 任务状态；每 2-5 秒轮询一次，直到 status 为 succeeded/failed/cancelled/timed_out"
parameters:
  task_id:
    type: string
    description: "phone_agent 提交时返回的 task_id"
execution:
  method: GET
  url: http://127.0.0.1:9001/tasks/{{task_id}}
rules:
  - status 为 queued/running 时继续轮询，不要重复提交同一指令
  - status 为 succeeded 才算完成；failed/cancelled/timed_out 时把返回的 error/日志尾部报告给用户（timed_out 表示执行超过 AUTOGLM_TIMEOUT，默认 300 秒）
  - 超时未到终态时报告 task_id 和最后状态，不要假定成功
```

轮询示例（bash）：

```bash
TASK_ID=$(curl -s -X POST http://127.0.0.1:9001/tasks \
  -H "Content-Type: application/json" \
  -d '{"instruction": "回到桌面并打开系统设置"}' | python3 -c 'import sys,json;print(json.load(sys.stdin)["task_id"])')

while true; do
  STATUS=$(curl -s "http://127.0.0.1:9001/tasks/$TASK_ID" | python3 -c 'import sys,json;print(json.load(sys.stdin)["status"])')
  echo "status: $STATUS"
  case "$STATUS" in
    succeeded|failed|cancelled|timed_out) break ;;
  esac
  sleep 3
done

# 终态后取完整结果（含失败原因与日志尾部）
curl -s "http://127.0.0.1:9001/tasks/$TASK_ID"
```

---

## AgentSkills 集成

本仓库提供多个 OpenClaw AgentSkills：手机自动化闭环 + macOS GUI 自动化。

### 技能列表

#### 手机自动化（Android + AutoGLM）

| 技能 | 作用 | 状态改变 | 说明 |
|------|------|---------|------|
| `phone-observe` | 观察屏幕状态 | ❌ 不改变 | 仅读取当前屏幕状态（弹窗、元素、文本） |
| `phone-plan` | 规划下一步操作 | ❌ 不改变 | 根据目标和状态生成一条操作指令 |
| `phone-control` | 执行操作 | ✅ 改变 | 通过 AutoGLM 执行自然语言指令 |
| `phone-loop` | 串行自动化闭环 | ✅ 改变 | 自动化执行 observe → plan → act → observe |

#### macOS GUI 自动化（Peekaboo）

| 技能 | 作用 | 技术栈 | 说明 |
|------|------|--------|------|
| `atlas-chatgpt-ui` | ChatGPT Atlas 自动化 | Peekaboo (macOS GUI) | 编排器：调用 /peekaboo 完成打开、提问、读取回答的完整流程 |

### 技能文件

所有技能文件位于 `skills/` 目录：

**手机自动化：**
- `phone-observe.skill` - 观察技能
- `phone-plan.skill` - 规划技能
- `phone-control.skill` - 控制技能
- `phone-loop.skill` - 闭环技能

**macOS GUI 自动化：**
- `atlas-chatgpt-ui.skill` - ChatGPT Atlas 自动化

### 安装技能

将 `.skill` 文件复制到 OpenClaw 的 skills 目录，重启 OpenClaw 即可加载。

```bash
# 复制技能到 OpenClaw
cp skills/*.skill /opt/homebrew/lib/node_modules/openclaw/skills/public/

# 重启 OpenClaw（如果需要）
openclaw gateway restart
```

### 使用方式

#### 1. 单步操作

直接使用 `phone-control` 执行单个操作：

```
/phone-control 打开微信
```

#### 2. 规划与执行

先观察，再规划，最后执行：

```
/phone-observe
/phone-plan 给张三发消息 <观察结果JSON>
/phone-control <规划结果>
```

#### 3. 自动化闭环

使用 `phone-loop` 自动完成多步任务：

```
/phone-loop 目标：打开微信进入聊天列表；轮次：3
```

#### 4. JSON 输入（phone-loop）

```json
/phone-loop {
  "goal": "在微信中搜索张三并打开聊天",
  "max_rounds": 5,
  "stop_keywords": ["与张三的聊天", "张三"]
}
```

### 技能特性

#### phone-observe
- 获取当前屏幕状态（JSON 格式）
- 包含 alerts（弹窗）、elements（元素）、texts_top（文本）
- 不改变手机状态

#### phone-plan
- 根据目标 + 当前状态规划下一步操作
- 仅输出一条指令（<30 汉字）
- 敏感操作检测（发消息/支付/删除等）
- 信息不足时要求再观察

#### phone-control
- 通过 AutoGLM 执行自然语言指令
- 超时控制（默认 30 秒）
- 错误处理与排错建议
- 敏感操作需先确认

#### phone-loop
- 串行执行 observe → plan → act → observe
- 自动判断任务达成
- 最大轮次限制（默认 3）
- 失败保护与排错建议
- 支持敏感操作确认

#### atlas-chatgpt-ui
- 编排者：调用 /peekaboo 完成所有 UI 操作
- 不直接做任何 UI 自动化细节
- 安全合规：不绕过登录、不记录敏感数据
- 完整流程：打开 → 登录检查 → 提问 → 读取回答

### 调用模式

#### 手机自动化：phone-loop 协调者

```
/phone-loop 用户目标
  ↓
  编排以下步骤：
  - /phone-observe
  - /phone-plan
  - /phone-control
  ↓
  返回结果
```

#### macOS GUI 自动化：atlas-chatgpt-ui 编排者

```
/atlas-chatgpt-ui 用户问题
  ↓
  编排以下步骤：
  - /peekaboo 打开应用 "ChatGPT Atlas"
  - /peekaboo 检查登录状态
  - /peekaboo 点击新对话
  - /peekaboo 输入问题
  - /peekaboo 点击发送
  - /peekaboo 等待回答
  - /peekaboo 提取回答
  ↓
  返回回答正文
```

### 技能协作流程

```
用户目标
  ↓
phone-loop (协调者)
  ↓
phone-observe → phone-plan → phone-control
  ↓
达成？ → 否 → 继续
  ↓ 是
  完成
```

### 示例

#### 示例 1：给张三发消息

```
/phone-loop 目标：在微信中搜索张三并发送消息"你好"；轮次：5
```

**执行流程：**
1. observe: 桌面
2. plan: 打开微信
3. control: ✅ 打开微信
4. observe: 微信首页
5. plan: 点击搜索
6. control: ✅ 点击搜索
7. observe: 搜索页
8. plan: 在搜索框输入 张三 并回车
9. control: ✅ 在搜索框输入 张三 并回车
10. observe: 搜索结果
11. plan: 点击 张三
12. control: ✅ 点击 张三
13. observe: 聊天界面
14. plan: [敏感操作] 需要确认
15. 用户: 确认
16. control: ✅ 在输入框输入 你好 并发送
17. observe: 已发送
18. ✅ 任务达成

#### 示例 2：敏感操作确认

```
/phone-loop 目标：给张三发消息；轮次：5
```

当到达发送消息步骤时，会输出：

```
⚠️ 需要确认：是否发送消息给张三？（回复'确认'后继续执行）
当前轮次: Round 5
待执行指令: 在输入框输入 你好 并发送
```

用户回复"确认"后继续执行。


#### 示例 3：macOS GUI 自动化（atlas-chatgpt-ui）- 示例 1

使用 Peekaboo 在 macOS 上操作 ChatGPT Atlas：

```
/atlas-chatgpt-ui 用一句话解释 ctx-size
```

**执行流程：**
1. /peekaboo 打开应用 "ChatGPT Atlas"
2. /peekaboo 检查登录状态 → 已登录
3. /peekaboo 点击新对话
4. /peekaboo 定位输入框 → ✅ 找到
5. /peekaboo 输入："用一句话解释 ctx-size"
6. /peekaboo 点击发送 → ✅ 成功
7. /peekaboo 等待回答 → 5 秒完成
8. /peekaboo 读取回答 → ✅ 成功

**输出：**
```
ctx-size（上下文大小）是指语言模型在生成文本时能够参考的上下文窗口大小。
```

#### 示例 4：macOS GUI 自动化（atlas-chatgpt-ui）- 示例 2

使用 Peekaboo 在 macOS 上操作 ChatGPT Atlas：

```
/atlas-chatgpt-ui 总结 phi-3-vision 在手机 UI 观察中的优势
```

**执行流程：**
1. /peekaboo 打开应用 "ChatGPT Atlas"
2. /peekaboo 检查登录状态 → 已登录
3. /peekaboo 点击新对话
4. /peekaboo 定位输入框 → ✅ 找到
5. /peekaboo 输入："总结 phi-3-vision 在手机 UI 观察中的优势"
6. /peekaboo 点击发送 → ✅ 成功
7. /peekaboo 等待回答 → 8 秒完成
8. /peekaboo 读取回答 → ✅ 成功

**输出：**
```
Phi-3-Vision 在手机 UI 观察中的优势包括：
1. 轻量级设计
2. 快速推理
3. 多模态理解
...
```
### 技能文档

每个技能的 `.skill` 文件包含完整的 SKILL.md 文档，详细说明使用方法、参数、示例等。

**查看技能内容：**

`.skill` 文件是 zip 格式，需要解压后查看：

```bash
# 解压技能文件
unzip phone-control.skill

# 查看文档
cat phone-control/SKILL.md
```

**注意：**
- 文件编码为 UTF-8，使用支持 UTF-8 的解压工具（如 macOS/Linux 的 `unzip`、Windows 的 7-Zip）
- GitHub 无法直接预览 `.skill` 文件内容（二进制 zip 格式），需要下载后解压查看
- OpenClaw 会自动加载 `.skill` 文件，无需手动解压

---

## 常见问题排查

### 1. llama-server 启动失败
- 检查模型文件路径是否正确
- 不要使用不支持的参数（如 `--log-format`）
- 检查端口 8081 是否被占用

### 2. AutoGLM 报 SOCKS 错误
```bash
./venv/bin/pip install 'httpx[socks]'
```

### 3. ADB 设备 unauthorized
- 在手机上启用"USB 调试"
- 重新连接 ADB
- 检查手机是否弹出授权对话框

### 4. 模型推理缓慢
- 检查 GPU 内存是否足够（M4 推荐 12GB+）
- 尝试减小 `--ctx-size` 参数
- 考虑使用更高精度的量化模型

### 5. 多设备冲突
- 使用 `ANDROID_SERIAL` 环境变量指定目标设备
- 在 `autoglm_service.py` 中设置默认设备

---

## 后台运行建议

使用 systemd 或 launchd 管理后台服务：

### launchd (macOS)

用下面的命令生成 `~/Library/LaunchAgents/com.autoglm.llama-server.plist`。注意 launchd 不做变量展开，plist 里必须是展开后的绝对路径，所以用 heredoc 让 shell 在写入时把 `$HOME` 展开，不要把 `$HOME` 原样抄进 plist：

```bash
cat > ~/Library/LaunchAgents/com.autoglm.llama-server.plist <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.autoglm.llama-server</string>
    <key>ProgramArguments</key>
    <array>
        <string>/opt/homebrew/bin/llama-server</string>
        <string>--model</string>
        <string>$HOME/models/autoglm/AutoGLM-Phone-9B-Q4_K_M.gguf</string>
        <string>--mmproj</string>
        <string>$HOME/models/autoglm/AutoGLM-Phone-9B-mmproj.gguf</string>
        <string>--ctx-size</string>
        <string>16384</string>
        <string>--host</string>
        <string>127.0.0.1</string>
        <string>--port</string>
        <string>8081</string>
        <string>--alias</string>
        <string>autoglm-phone-9b</string>
    </array>
    <key>RunAtLoad</key>
    <true/>
</dict>
</plist>
EOF
```

加载服务：
```bash
launchctl load ~/Library/LaunchAgents/com.autoglm.llama-server.plist
```

---

## 维护

### 重启服务
```bash
# 重启 llama-server
launchctl unload ~/Library/LaunchAgents/com.autoglm.llama-server.plist
launchctl load ~/Library/LaunchAgents/com.autoglm.llama-server.plist

# 重启 AutoGLM Service（任意目录执行）
ANDROID_SERIAL=<你的手机序列号或IP:端口> ~/code/Open-AutoGLM/venv/bin/python ~/code/autoglm-phone-agent-sop/autoglm_service.py
```

### 日志查看
```bash
# llama-server 日志
launchctl logs com.autoglm.llama-server

# AutoGLM Service 日志（运行在终端）
# 直接查看终端输出
```

---

## 性能参考

- **模型加载时间**: ~5 秒
- **首次推理**: ~10-30 秒
- **后续推理**: ~5-15 秒/步
- **GPU 显存占用**: ~8-10GB (M4)
- **完整任务耗时**: 30-120 秒（取决于复杂度）

---

## 参考资源

- [Open-AutoGLM GitHub](https://github.com/zai-org/Open-AutoGLM)
- [llama.cpp](https://github.com/ggerganov/llama.cpp)
- [AutoGLM-Phone-9B](https://huggingface.co/models)

---

*文档版本: 1.0*
*最后更新: 2026-02-01*
