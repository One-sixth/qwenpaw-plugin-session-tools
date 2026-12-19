# 🛠️ QwenPaw 会话增强工具 (qwenpaw-plugin-session-tools)

为 QwenPaw 提供会话管理能力：**回退对话**、**重新生成回复**、**删除消息**、**静默记录**、**查看消息**。

> v2.8.0 起全面适配 QwenPaw 2.3.1：插件自带的分叉（`/fork`、🍴 按钮）已移除，
> 分叉请用 QwenPaw 原生「分叉」按钮（官方 Turn fork，带会话谱系）。
>
> v2.11.0 起 regen/rewind/delete 统一走**抹除式历史回退**：物理删除事实事件并真回退模型
> > context，不是只改 UI 展示的遮蔽（掩耳盗铃）。
> > v2.12.0 起定位键统一为 `client_message_id`（= turn_id 剥 `client:` 前缀的裸 uuid），全面废弃
> > `original_id`，legacy JSON 路径整体砍掉（老会话已全量迁移到 transcript）。详见下方「工作原理」。
> > v2.12.1 起 slash `/rewind` `/regen` 的目标从当前 context 选取（与气泡按钮口径一致），
> > 修复上下文压缩后从 transcript 全历史选目标导致的「client id 缺失」失败。

支持两种使用方式：
- **WebUI 按钮**：在消息气泡下方显示操作按钮
- **控制台命令**：通过 `/rewind`、`/regen`、`/noreply` 命令操作（任意通道）

## 📋 功能

### WebUI 按钮

| 按钮 | 用户消息 | 助手消息 | 说明 |
|------|---------|---------|------|
| ⏪ 回退 | ✅ | ✅ | 回退到该消息（抹除它及之后所有轮），文本填入输入框 |
| 🗑 删除 | ✅ | ✅ | 只删除该轮（用户消息 + 助手回复 / 工具链），保留后续轮 |
| 🔄 重新生成 | ✅ | ✅ | 回退到该用户消息，原样重发（含附件）并让 AI 重新生成 |
| 🔍 查看消息 | ✅ | ✅ | 按消息 ID 弹出该消息的完整 JSON（调试用，默认隐藏） |

> 🔍 查看消息按钮默认隐藏，开启：`localStorage.setItem('SessionTools.debug', 'true')` 后刷新。

所有破坏性按钮（回退 / 删除 / 重新生成）都是**先校验消息 ID 是否就绪，不存在直接提示
「找不到消息 ID，请等几秒后或刷新页面后重试」，确认存在后才弹确认框**。问答完成后立刻点
按钮、消息属性尚未就绪时会直接出提示，不会先弹确认框让你白点一次。

### 控制台命令

| 命令 | 功能 | 说明 |
|------|------|------|
| `/rewind [N]` | ⏪ 回退 N 轮对话 | 抹除最后 N 轮的真回退，默认 1 轮 |
| `/regen` | 🔄 重新生成回复 | 抹除上一轮并真回退 context，重发原文 |
| `/noreply 消息` | 📝 静默记录 | 记录用户消息但不触发 AI 回复 |

### 使用示例

**WebUI**：
- 点击用户或助手消息的 ⏪ → 回退到该消息，文本填入输入框
- 点击消息的 🗑 → 删除该轮（后续轮保留）
- 点击用户或助手消息的 🔄 → 回退到该用户消息，原样重发（含附件）并重新生成回复
- 分叉请用助手消息上的 QwenPaw 原生「分叉」按钮（插件不再提供 🍴）

**控制台**：
```
/rewind         → 回退 1 轮
/rewind 3       → 回退 3 轮
/regen          → 重新生成上一条回复
/noreply 收到   → 记录"收到"但不触发 AI 回复
```

## 📦 安装

**方式一：Release 安装包（推荐）**

先用打包脚本生成 zip（plugin.json 置于包根，含 README / LICENSE / CHANGELOG，排除测试与内部记忆）：

```bash
python scripts/build_release.py
```

再用 qwenpaw 命令安装（版本号以 `plugin.json` 为准）：

```bash
qwenpaw plugin install dist/qwenpaw-plugin-session-tools-v2.12.2.zip --force
```

**方式二：源码目录**

```bash
qwenpaw plugin install D:\Data\github_repo\qwenpaw-plugin-session-tools --force
```

热安装后刷新页面（Ctrl+F5）生效。验证：`qwenpaw plugin list` 应看到「QwenPaw会话增强工具 (v2.12.2)」。

## 🏗️ 架构

```
session-tools/
├── plugin.json        # 插件元数据（type=command，SDK 1.2.0）
├── plugin.py          # 入口：slash 命令 + HTTP API（5 个路由）
├── session_ops.py     # 核心操作：抹除内核 erase_and_rewind（纯 transcript 路径）
├── scripts/
│   └── build_release.py    # 打包 zip 安装包
├── frontend/
│   └── index.js       # WebUI 前端：按钮注册、API 调用
├── test_find_message.py   # 单元测试（消息/身份/内容重建）
├── test_erase_core.py     # 抹除内核单测（成功路径 + 守门分支）
└── README.md          # 本文件
```

### 关键设计

- **抹除内核**：`erase_and_rewind()`（session_ops.py）是 regen/rewind/delete 与 slash 命令的统一内核，物理删事件 + 重建投影 + 真回退模型 context，无遮蔽回退路径。
- **消息定位**：统一按 `client_message_id`（= turn_id 剥 `client:` 前缀的裸 uuid，user 消息发送时前端即写入，立即可用）；`original_id` 已废弃（服务端回填、新消息到达时尚未就绪）。属性未就绪时提示用户稍后重试。
- **Slash 命令**：通过 SDK `context.register_command(CommandSpec(...))` 注册（v2.9.0 起纯 SDK 1.2.0）。
- **HTTP API**：5 个路由（regen / rewind / delete message / get message / info），供 WebUI 按钮调用。
- **纯 transcript**：legacy JSON 路径已砍（老会话全量迁移到 transcript）；抹除内核走 event_log + rebuild + replace_runtime_state。

## ⚙️ 工作原理

### 抹除式历史回退（v2.11.0）

旧方案 P2 只造遮蔽 turn 改 UI 展示、**不改模型 context**——历史仍完整留在
`session_runtime.state_json` 的 `agent.state.context`，`SessionLoadHook` 每请求读它，模型仍看旧回复。
v2.11.0 改为物理抹除：

1. `catalog._lease` + `store._transaction()`（RLock + BEGIN IMMEDIATE，可重入）内执行，失败全回滚。
2. `find_turn_for_message(client_message_id=裸uuid)` 定位目标 turn（助手气泡的 turn_id 已归一化为裸 client id）。
3. 检查无未完成的回合（有在跑的 run 则拒绝操作）。
4. 删 `projection_turn_usage`（FK 依赖）→ 按 turn_id 删 `event_log`（保留 `session.created` / `runtime.committed`）。
5. `rebuild_projections` 从剩余事件重建全部投影（UI / 消息 / 块 / runtime / FTS）。
6. **最后** `replace_runtime_state` 真截断 context + 清 summary/scroll/reply_id/auto_memory。
   顺序关键：先截断再 rebuild 会被 revision 覆盖。

抹除语义：
- **regen / rewind**：截断到目标用户消息之前（抹除目标及之后所有轮）。
- **delete**：只挖掉目标单轮（含其助手/工具链），保留前后轮。

### 消息定位：`client_message_id` 唯一键（v2.12.1）

所有按钮按 `ctx.data` 中的 client id 定位，它是唯一路径：

```
用户气泡：input[0].metadata.qwenpaw_client_message_id（裸 uuid，发送时即写入）
助手气泡：output[0].metadata.qwenpaw_transcript_position.turn_id = "client:<uuid>"
          → 剥 client: 前缀得裸 uuid
    → 内核 find_turn_for_message(client_message_id=裸uuid) 定位 turn
    → 查看消息：transcript 分页检索 get_message_from_transcript（按 next_before 游标翻页）
    → 未找到 / 属性未就绪 → 提示「请等几秒后或刷新页面后重试」
```

`original_id` 由服务端回填、新消息刚到达时尚未就绪（必须刷新才出现），已全面废弃；
legacy JSON 路径已砍（老会话全量迁移到 transcript）。宿主 `find_turn_for_message`
只接受 `message_id` / `client_message_id` 两参数，无 `turn_id` 参数——`turn_id` 本质是
`client:` + 裸 uuid，前端统一归一化到 client id。client id 的
`ORDER BY created_at DESC LIMIT 1` 天然符合重发"截在最后一次"语义。

slash 命令（`/rewind` `/regen`）的目标同样从**当前 context 里带 cid 的 user 消息**选取
（`list_context_user_rounds()`），不是 transcript 全历史——抹除内核按 cid 在 context 里找截断点，
上下文压缩后 transcript 旧消息的 cid 已不在 context 中，从 transcript 选目标会报「client id 缺失」。
`/rewind N` 超出 context 可回退轮次时明确提示「更早的轮次已被上下文压缩，无法精确回退」并列出当前可退轮次。

### 会话数据位置

| 数据 | 位置 | 用途 |
|------|------|------|
| 新会话 UI 投影 | `transcripts/<storage_id>.db`（event_log → transcript_turns/messages/blocks） | 气泡、消息展示 |
| 新会话模型 context | 同上 `session_runtime.state_json` | `SessionLoadHook` 每请求读取 |
| （legacy JSON 已移除） | 老会话已全量迁移到上述 transcript 库 | —— |
| recall 检索 | `history.db` + `conversation_history`（FTS） | 历史检索层 |

> 已知可接受残留：`conversation_history` / `history.db` 仍含被抹除原文（非自动注入模型，仅 FTS 检索可见）。

### WebUI 按钮流程

- **⏪ 回退 / 🔄 重新生成**：抹除目标及之后轮 → 真回退 context → 返回原用户消息文本/完整 content → 前端普通重发
- **🗑 删除**：抹除目标单轮（保留后续轮）→ 真回退 context → 刷新页面
- **🔍 查看消息**：按 client id 取完整消息 JSON 弹出

破坏性操作执行前会先停止目标会话运行中的流式输出（幂等，带超时），从时序上保证操作期间会话不再变化；
写入前另有 expect_count 乐观并发校验防覆盖。

### 控制台命令

`/rewind`、`/regen` 用身份解析（从宿主 ChatSpec 取真实 user_id/channel）定位当前会话历史，走与 WebUI
相同的抹除内核；`/noreply` 把消息静默写入 transcript（start/finish turn，不触发回复）。

## 🔧 技术细节

- **运行目录**：`~/.qwenpaw/plugins/qwenpaw-plugin-session-tools/`
- **插件类型**：`command`（SDK 1.2.0）
- **附件回灌**：从下载提示占位符提取已上传媒体路径并**重建** content 块——按扩展名分型为
  image(`image_url`)/video(`video_url`)/audio(`data`)/file(`file_url`+`file_name`)，与网页发送一致；
  file_url 是本地路径，宿主自动拼 `file://`，**无需重新上传**。
- **多 agent 支持**：HTTP API 的 workspace / transcript_store 解析跟随当前 agent
  （`get_agent_for_request`，优先级 agent_id → request.state.agent_id → X-Agent-Id → active agent）。
- **调试开关**：`localStorage.setItem('SessionTools.debug', 'true')`

## 📝 注意事项

- **修改后需要 Ctrl+F5 硬刷新**，浏览器可能缓存旧 JS。
- **问答完成后立刻点按钮**：消息属性可能尚未就绪，会提示「请等几秒后或刷新页面后重试」。
- **回答生成中点按钮**：会提示会话有未完成的回合，请等回复结束后重试。
- **🔄 regen 后自动刷新（v2.12.2）**：slash `/regen` 抹除并在后端重新生成后，推一条 `[SessionTools刷新]` 气泡到按会话 channel `stq:<chat_id>`；前端 5s 轮询 take 消费（读走即删、天然幂等），识别到即整页 reload 看到新回复。页面后台时暂停轮询、回前台补一次。不会误刷别的会话、不弹 toast。
- **回退/删除刷新前清残留**：清 `qwenpaw_pending_user_msg_*`（防假气泡复活），不碰输入框草稿。
- **`/noreply` 不会触发 AI 回复**，仅记录用户消息。

## 🧩 依赖

- QwenPaw >= 2.3.1（SDK 1.2.0）
- Python >= 3.10

## 🧪 测试

```bash
python -m pytest -q
```

覆盖消息定位/内容重建/身份解析/抹除内核成功路径与守门分支（含变异验证守门）。

## 📄 许可

MIT License

## 👥 作者

- [one-sixth](https://github.com/one-sixth)
