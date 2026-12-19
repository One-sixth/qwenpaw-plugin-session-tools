# 改进方案：slash `/regen` 后台线程两段式（简化版）

> 状态：v2.12.2 已实施。除两段式 regen 外，新增「发信后推 `[SessionTools刷新]` 气泡 → 前端探针识别即整页 reload」。消费语义按作者最终定稿：气泡写按会话 channel `stq:<chat_id>`，前端只对当前会话 channel 一次 take 消费（读走即移除），各页面互不抢（全局单 channel 会被非目标页面抢走已放弃）；其他插件通知不读不消费。store 超时 60s 未取自动清除、500 条上限。此语义从根上消除 F 路 BLOCKER（非消费+sessionStorage 去重致循环刷新）。90 passed + 真实副本 E2E（同 channel / 一次 take 全消费 / 再 take 无残留）通过。待打包热装 + 真机测。

## 一、要解决的问题

真机 bug：旧版 slash `/regen` 在抹除成功后用 `replace_input` 在当前 slash turn 里重发，导致
`ValueError: transcript turn does not exist`（`transcript.py:2235`）与
`ValueError: event idempotency conflict`（`transcript.py:234`）。表现为助手端输出半截思考卡住，刷新后上一个 user 提问消失。

根因：console slash 请求无 `delivery_id`，`TranscriptRecorder._resolve_turn_id` 用 input metadata 的 client id 解析出 `turn_id = client:<目标cid>`，与目标 user turn 撞成同一个；`start_turn` 对已存在 turn_id 幂等不新建 running turn，抹除把当前 slash turn 自己一起抹掉，recorder 随后写消息即抛错。

对照：`/rewind` 返回纯文本 reply → 宿主 `runtime.py:137-141` 置 `skip_agent=True` → 不在当前 turn 里二次重发 → 正常。

## 二、方案（定调：保留自动重新生成，不同于 `/rewind`）

后端开一个后台 task；slash handler 只负责打包命令 + 回 ack；worker 等会话静止 → rewind → 发提示词生成。

### 流程

1. **handler（slash 侧，立刻返回）**
   - 从当前 context 取最后一条带 client id 的 user 消息（复用 `list_context_user_rounds`），得 `target_cid` 与提示词 `prompt_text`（附件按 q2 决策不保真，见第四节）。
   - 打包命令包 `cmd = {sid, uid, channel, target_cid, prompt_text}`。
   - 捕获裸对象 `ws`（task 运行时 `ctx` 已退出，不能传 ctx）：`mgr = ctx._plugin._loader.registry.get_workspace_manager()`；`ws = await mgr.get_agent(ctx.workspace_id)`。写法与宿主 `plugins/_checkpoints.py:36-38` 一致。
   - `task = asyncio.create_task(worker(ws, cmd))`，登记到模块级 set 防 GC；`return _sdk_reply("🔄 正在 regen…（稍后刷新查看）")`。

2. **worker（后台 coroutine）**
   - **等静止（q0 收敛）**：轮询"会话有无未完成 turn"，无未完成才继续；有则 `sleep` 后再查，带总超时。
     - 依据：slash 返回 reply 后虽 `skip_agent=True`（`runtime.py:137-141`），但 `recorder.start()` 打开的 turn 会在 `finally → settle() → recorder.finish("completed")`（`workspace.py:616-655`）瞬间收尾（不跑 LLM），故会话很快静止。轮询最多短暂看到 slash 自己的 turn running，随即 completed。
     - 因此**去掉当前实现的 `asyncio.wait({cur_task})`**——不再依赖捕获 task 引用，worker 用 idle 轮询更解耦。
   - **rewind**：`erase_and_rewind(catalog, sid, uid, channel, client_message_id=target_cid, include_after=True)` —— 抹除目标及之后所有 turn + 真回退 context。
   - **发提示词生成**：抹除成功后，用 `prompt_text` 构造**全新 client id** 的 user 请求（content 为 `{"type":"text","text":prompt_text}`），`request_context={"source":"slash_regen"}`，`stream_query` 完整 drain（回复落盘 transcript，前端刷新可见）。
   - **失败兜底（q1）**：见第四节第 1 条。

### 为什么可行（已实测/考证的事实）

- `asyncio.create_task` + 提前捕获裸 `ws`：隔离副本端到端验证通过；取 ws 写法与官方 `_checkpoints.py:36-38` 一致。
- `Runtime.normalize_request(dict)` → `AgentRequest`（`runtime.py:646-661`）；常量 `QWENPAW_CLIENT_MESSAGE_ID_KEY = "qwenpaw_client_message_id"`（`constant.py:144`）；全新 cid → recorder 建 `client:<新cid>` 全新 turn（`transcript_recorder.py:366-377`），不撞被抹目标。
- `stream_query` 是 async generator（`workspace.py:461`），完整 drain 才触发 `recorder.start()` / `finish()` 落盘。
- slash turn 的 settle：`workspace.py:616-655` 的 `settle()` 在 `finally` 里无条件 `recorder.finish("completed")`，故 slash 返回的 turn 会正常关闭，会话可达静止。

## 三、两路复审结论（均已逐条抽验源码）

- **复审 A（机制核对）：CONCERNS** —— 核心机制全部属实，方案可落地；缺口在失败提示未接线、护栏无 session 过滤、附件保真、并发去重。
- **复审 B（风险挑刺）：BLOCKER** —— 核心承诺"失败不比现状更糟"不成立，存在静默数据丢失路径。

抽验属实的关键发现：

1. `send_event` 只发 `object=="message" and status==Completed` 的 event，错误文本会被 `return` 静默丢弃（`base.py:2831-2832`）。不可用它发错误提示；可行替代是 `send_text`（`manager.py:2171`）。
2. `recorder.start()` 无条件执行（`workspace.py:683`），slash 自己会开 turn；但 `settle()` 保证其 finish（:655）。
3. `event_log` 没有 `session_id` 列（`event_schema.py:13-27`），抹除内核护栏 SQL 是全局的（`session_ops.py:516-521`）；要给 idle 判据加 session 过滤必须 JOIN `transcript_turns`（该表有 session_id）。
4. `list_context_user_rounds` 只返回 `{client_message_id, text}`（`session_ops.py:352`），**不返回 content**——因此"命令包带完整 content（含图片/文件）"不成立。

## 四、处置决策（用户已拍板 + 待确认项）

1. **失败兜底（q1 已定：`send_text` 可见提示）**：失败定义为"抹除后 `stream_query` 重新生成失败"（含 LLM 回复失败、发请求到后端失败），后果是原消息已删、新回复没落盘。处置 = 用 `ws.channel_manager.send_text(...)` 发一条可见提示（如"重新生成失败，原消息已删除，请手动重发"）+ 保留 `logger.exception`。抹除不可逆，原消息回不来，但至少不留静默黑洞。

   **`send_text` 投递链路与局限（用户追问，已查证）**：
   - 链路：`ws.channel_manager.send_text(channel, user_id, session_id, text)`（`manager.py:2171`）→ console channel `send_content_parts`（`console/channel.py:837`）→ ① `_print_parts` 打印到控制台 stdout；② `push_store_append(sid, body)` 写进 console 推送 store。
   - 前端展示：前端轮询 `GET /console/push-messages?session_id=...`（`console.py:809`）取到后，在当前会话聊天区显示为一条消息气泡。
   - **局限（必须知道）**：该 store 是**内存态、take 取走即删、60 秒过期**（`console_push_store.py:16-19`），不写 transcript。因此提示只在前端正好轮询的 60 秒窗口内可见；若用户晚于 60 秒才刷新，提示已消失，最终仍是"原消息被删 + 无持久提示"。结论：`send_text` 是"比静默好一点"的尽力而为提示，不是持久化保障。若要持久提示，得另走写 transcript 的路（本轮不做）。
2. **附件保真（q2 已定）**：不补。接受纯图片/文件消息 regen 后变成纯文本/空消息。`_clean_content_blocks` 白名单不含 `source/url/filename`，本轮不改。
3. **等静止方式（q0 已定）**：idle 轮询，去掉 `asyncio.wait({cur_task})`。总超时与"是否加 session 过滤"属实现细节，实施时定（见下）。
4. **护栏 session 过滤**：B 路指出全局护栏会误挡，但这是既存问题（按钮 regen 同样受影响且正常），非本方案新增；本轮不单独修，实施 idle 判据时顺带评估。
5. **并发去重**：`_REGEN_STAGE2_TASKS` 只防 GC、无 per-session 去重；同会话多次 `/regen` 或用户新消息与 regen 并发仍有互踩风险。列为已知边界，实施时评估是否加去重。
6. **文档措辞**："slash 不写 turn"已订正为"不在当前 turn 里二次重发"，与根因对齐。

## 五、与当前工作树实现的关系

当前 `plugin.py:_regen_stage2` 已实现主体（create_task + `asyncio.wait({cur_task})` + 抹除护栏 6×0.5s 重试 + 全新 cid 新请求 drain；63 passed、副本 E2E GO、A 复审机制 SAFE）。本方案相对它的改动：

- `asyncio.wait({cur_task})` + 护栏重试 → 改为 idle 轮询（q0），不再捕获 task 引用。
- 提示词从"抹除后读 `rewound_content`" → "handler 打包 `prompt_text`，worker 直接用"。
- 失败路径从 `logger.exception` → `send_text` 可见提示（q1，待确认）。
- 附件不保真（q2，维持现状）。
- 其余（捕获裸 ws、`request_context`、全新 cid、stream_query drain）不变。

## 六、验收标准（实施后）

- 新消息后**不刷新**直接 `/regen`：立刻看到 ack；刷新后出现全新回复；旧 user 提问被抹；后续追问不引用被抹内容。
- `qwenpaw.log` 无 `transcript turn does not exist` / `event idempotency conflict`。
- 抹除后生成失败时前端有可见提示（非静默数据丢失）。
- 副本端到端 + 无上下文对抗复审通过后，再打包/热装/真机测。

## 七、明确不做

- 不回退到旧遮蔽行为、官方 `regenerate_from` 遮蔽路径、`SESSION_TOOLS_MASK_MODE`。
- 不恢复 `created_at` / `original_id` 时间定位、不恢复 legacy JSON 路径。
- 不让 `/regen` 退化成 `/rewind`（必须自动重新生成）。
- 本轮只更新本文档，不改代码、不打包、不热装。
