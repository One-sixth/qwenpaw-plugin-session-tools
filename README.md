# 🛠️ QwenPaw会话增强工具 (qwenpaw-plugin-session-tools)

为 QwenPaw 提供会话管理能力：**回退对话**、**分叉会话**、**重新生成回复**、**删除消息**、**静默记录**。

支持两种使用方式：
- **WebUI 按钮**：在消息气泡下方显示操作按钮
- **控制台命令**：通过 `/rewind`、`/fork`、`/regen`、`/noreply` 命令操作

## 📋 功能

### WebUI 按钮

| 按钮 | 用户消息 | 助手消息 | 说明 |
|------|---------|---------|------|
| ⏪ 回退 | ✅ | ✅ | 删除该消息及之后所有，文本填入输入框 |
| 🍴 分叉 | ✅ | ✅ | 从该位置创建新会话 |
| 🗑 删除 | ❌ | ✅ | 删该用户消息+对应助手回复（或仅用户消息若无回复） |
| 🔄 重新生成 | ✅ | ✅ | 回退到该用户消息，原样重发（含附件）并让 AI 重新生成 |

> 🔍📄 探查按钮默认隐藏，开启：`localStorage.setItem('SessionTools.debug', 'true')` 后刷新

### 控制台命令

| 命令 | 功能 | 说明 |
|------|------|------|
| `/rewind [N]` | ⏪ 回退 N 轮对话 | 删除最后 N 组用户+助手消息，默认 1 轮 |
| `/fork [N]` | 🍴 分叉新会话 | 从 N 轮前分叉出新会话（默认 0=全部分叉） |
| `/regen` | 🔄 重新生成回复 | 删掉最后一轮，让 AI 重新生成 |
| `/noreply 消息` | 📝 静默记录 | 记录用户消息但不触发 AI 回复 |

### 使用示例

**WebUI**：
- 点击用户或助手消息的 ⏪ → 回退到该消息，文本填入输入框
- 点击任意消息的 🍴 → 从该位置分叉新会话
- 点击助手消息的 🗑 → 删除该用户消息+其助手回复（若无助手回复则仅删用户）
- 点击用户或助手消息的 🔄 → 回退到该用户消息，原样重发（含附件）并重新生成回复

**控制台**：
```
/rewind         → 回退 1 轮
/rewind 3       → 回退 3 轮
/fork           → 完整复制当前会话为新会话
/fork 2         → 从 2 轮前分叉，保留最后 2 轮上下文
/regen          → 重新生成上一条回复
/noreply 收到   → 记录"收到"但不触发 AI 回复
```

## 📦 安装

**方式一：Release 安装包（推荐）**

先用打包脚本生成 zip（plugin.json 置于包根，含 README / LICENSE / CHANGELOG，排除测试与内部记忆）：

```bash
python scripts/build_release.py
```

再用 qwenpaw 命令安装：

```bash
qwenpaw plugin install dist/qwenpaw-plugin-session-tools-v2.6.5.zip --force
```

**方式二：源码目录**

```bash
qwenpaw plugin install D:\Data\github_repo\qwenpaw-plugin-session-tools --force
```

热安装后刷新页面（Ctrl+F5）生效。验证：`qwenpaw plugin list` 应看到「QwenPaw会话增强工具 (v2.6.5)」。

## 🏗️ 架构

```
session-tools/
├── plugin.json        # 插件元数据
├── plugin.py          # 入口文件：slash 命令 + HTTP API
├── session_ops.py     # 核心操作：会话文件读写、消息查找
├── scripts/
│   ├── build_release.py    # 打包 zip 安装包
│   └── drill_real_db.py    # 真库副本演练（回归工具，不动真库）
├── frontend/
│   └── index.js       # WebUI 前端：按钮注册、API 调用
└── README.md          # 本文件
```

### 关键设计

- **消息定位**：优先使用 `original_id`（UUID，对应 session 文件 `msg.id`）精确匹配，不可用时回退到 `created_at` 按角色定位（assistant 区间匹配 / user 渐进窗口，v2.5.3）
- **Slash 命令**：通过 `register_slash_command()` 注册，返回 `Msg` 阻止 agent 继续，或返回 `None` 让 agent 继续处理
- **HTTP API**：提供 RESTful API 供 WebUI 按钮调用
- **会话操作**：`SessionOperator` 类封装会话文件读写，兼容新旧两种文件格式
- **WebUI 按钮**：通过 `chat.requestActions.add()`（用户消息）和 `chat.actions.add()`（助手消息）注册，React state 驱动

## ⚙️ 工作原理

### 消息定位：`original_id` 优先，`created_at` 按角色回退（v2.5.3）

所有按钮优先使用 `ctx.data` 中的 `original_id` 精确匹配消息 UUID；旧版 QwenPaw 无 `original_id` 时回退到 `created_at`，**不同角色用不同定位方法**：

```
ctx.data.input[0].metadata.original_id  (用户气泡)  ┐
ctx.data.output[0].metadata.original_id (助手气泡)  ┴→ 后端 find_message_by_id(msg_id=...)
                                                    → 按 session 文件 msg.id 精确匹配
ctx.data.created_at (Unix秒数 / ISO字符串)          ─→ 后端 find_message_by_created_at()
    ├─ assistant：区间匹配——msg.created_at ∈ [created_at, completed_at + 1s]
    │   （助手消息顶层 created_at 是首段保存时刻，必然落在 [发送, 完成] 区间内，
    │     区间随生成时长自适应，不受固定窗口限制；completed_at 缺失直接报错）
    └─ user：渐进窗口 ±1s → ±2s → ±3s（每层先按 role 过滤再判定）
多匹配时报 409 Conflict，未找到时报 404（提示刷新网页）
→ 返回消息索引 + 消息对象
```

**时区处理**：会话文件中的 `created_at` 是无时区本地时间（Asia/Shanghai），前端传参可能是 UTC 时间或 Unix 秒数。统一转成 Unix 秒数后比较，彻底绕开时区转换问题。

### WebUI 按钮

#### ⏪ 回退
```
1. 取 ctx.data.created_at → 后端定位消息
2. messages[:file_idx] 保留该消息之前
3. 返回删掉的消息文本（填入输入框）
4. 前端刷新页面
```

#### 🍴 分叉
```
1. 取 ctx.data.created_at → 后端定位消息
2. messages[:file_idx+1] 保留到该消息（含）
3. 创建新会话文件 + 注册到 chat_manager
```

#### 🗑 删除
```
1. 取 ctx.data.created_at → 后端定位消息
2. 用户消息：检查下一条是否是助手消息
   - 是 → 删用户+助手（end=file_idx+2）
   - 否 → 只删用户（end=file_idx+1）
3. 助手消息：删前面的用户+自己（start=file_idx-1, end=file_idx+1）
```

#### 🔄 重新生成（用户 / 助手气泡均可）
```
1. 取 ctx.data.created_at / original_id → 后端定位该气泡消息（用户气泡或助手气泡）
2. 从该位置向前找最近的用户消息索引 user_idx（用户气泡点按时命中的就是自己）
3. messages[:user_idx] 删除该轮及之后
4. 返回该用户消息的文本 + 完整 content（含附件）
5. 前端 POST /api/console/chat 原样重发（用后端回传的 user_id/channel），不依赖 DOM 按钮
6. 1.5 秒后刷新页面，SSE 断连后宿主后台继续 run、reconnect 接回
```

### 控制台命令

#### `/noreply 消息`
```
1. 解析 args 获取消息文本
2. 直接操作 session 文件追加一条用户消息
3. 返回 Msg 阻止 agent 继续处理
```

其他命令（`/rewind`、`/fork`、`/regen`）逻辑与 WebUI 按钮相同。

## 📂 会话文件位置

```
{workspace_dir}/sessions/{channel}/{user_id}_{sanitized_session_id}.json
```

支持新旧两种格式：
- **新格式**（`agent.state.context`）：Msg dict 列表，`created_at` 为 DateTime 对象
- **旧格式**（`agent.memory.content`）：[msg_dict, extra] 对列表

## 🔧 技术细节

- **运行目录**：`~/.qwenpaw/plugins/qwenpaw-plugin-session-tools/`
- **插件类型**：`command`
- **消息定位**：`created_at` 统一转 Unix 秒数比较；assistant 用 `created_at ~ completed_at + 1s` 区间匹配（v2.5.3），user 用渐进窗口 ±1/2/3s，多匹配时报错
- **regen 发送**：回退后直接 `POST /api/console/chat`（官方 SSE 接口，Bearer token + `X-Agent-Id`），不依赖 DOM 按钮类名定位
- **附件回灌**：后端从给模型的下载提示占位符（`用户上传文件...已经下载到 <path>` / 英文 / system-reminder）提取已上传媒体路径并**重建** content 块——按扩展名分型为 image(`image_url`)/video(`video_url`)/audio(`data`)/file(`file_url`+`file_name`)，与网页发送一致；file_url 是本地路径，宿主自动拼 `file://`，**无需重新上传**；前端回灌 `rewound_content`（v2.6.4）
- **调试开关**：`localStorage.setItem('SessionTools.debug', 'true')`
- **多 agent 支持**：`SessionOperator` 按 workspace_dir 缓存；HTTP API 的 workspace 解析跟随当前 agent（`get_agent_for_request`，优先级 agent_id → request.state.agent_id → X-Agent-Id → active agent），前端 `callApi` 用原生 fetch + `host.getSelectedAgentId()` 实时设置 `X-Agent-Id` header

## 📝 注意事项

- **修改后需要 Ctrl+F5 硬刷新**，浏览器可能缓存旧 JS
- **assistant 定位依赖 `ctx.data.completed_at`**（刷新前按钮上下文始终携带；缺失会直接报错提示开发者检查官方结构），user 气泡相近时间多条消息时报 409 Conflict
- **流式中刷新网页后气泡可能既无 `original_id` 且 `created_at=0`**（消息尚未持久化）——前端直接提示等 agent 回复完成后刷新，不发请求（v2.5.4）
- **🔄 regen 后 1.5 秒自动刷新**：SSE 断连后宿主后台继续 run，页面 reload 经 reconnect 接回；不再轮询 DOM 发送按钮
- **回退/删除刷新前清残留**：枚举两 storage 全量清 `qwenpaw_pending_user_msg_*`（防多 id 漏清导致假气泡复活），不碰输入框草稿 `qwenpaw_chat_input_draft_*`
- **`/noreply` 不会触发 AI 回复**，仅记录用户消息

## 🧩 依赖

- QwenPaw >= 2.0.0
- Python >= 3.10

## 📄 许可

MIT License

## 👥 作者

- [one-sixth](https://github.com/one-sixth)