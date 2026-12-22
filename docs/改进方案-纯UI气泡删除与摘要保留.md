# 改进方案：纯 UI 气泡删除与压缩摘要保留

> 状态：**已实施并交叉复审修净（按作者拍板选项 B：`agent.state.summary` 与
> `scroll.continuation_summary` 双保留；两路交叉复审 A/B 同指一个 BLOCKER——命令 turn
> `include_after=True` 跳过 context 截断，已修净并真实副本复验）**。
> 目标 fork 会话 `40c949e4-9682-410c-8b5d-7d6be5c80609`
> （`http://127.0.0.1:8088/chat/40c949e4-9682-410c-8b5d-7d6be5c80609`），
> `session_id=fork-7f45ad4a-8ef6-489f-a721-03234454f477`，`user_id=default`，`channel=console`，
> fork 自 `38fc08ef-0c4c-4127-af40-69cc84b4bc5f` 的 `legacy:11`。
> 两条实测报错：① 删除纯 UI 展示信息报「删除失败: 无法在模型 context 中定位目标 user 消息（client id 缺失）」；
> ② 删除回合后 `/compact_str` 变成「**No Continuation Summary**」，压缩摘要丢失。

## 一、根因实证

**问题一：命令 / 纯 UI turn 从未进入模型 context，却被强制要求找 context 截断点**
- 该会话 15 个 turn：`legacy:1..9` + 6 个 `client:`；当前模型 context 仅 8 条（4 个带 cid 的 user
  + 1 条无 cid 的压缩注入 user `ctx[0]` + 3 条 assistant）。
- `client:0582f21e...`（seq 11）= `/compact` 命令，输出 `✅ Compact Complete! ... Continuation summary: available via /compact_str`；
  `client:ea3db256...`（seq 14）与 `client:c6633e59...`（seq 15）= `/compact_str` 命令，输出 `**No Continuation Summary**`。
- 这些命令 turn 的 user 消息在 `transcript_messages` 中有 `client_message_id`，但**不进模型 context**
  （28/28 命令 turn 如此）。`erase_and_rewind` step4 取到 `target_cid`，step6 在 context 中找不到 →
  显式报「无法在模型 context 中定位目标 user 消息（client id 缺失）」并中止。
- 结论：不应把「命令/纯 UI turn 不在 context」与「真实对话轮被压缩摘出 context」混为一谈，
  前者无需截断 context，后者仍须按既定边界中止。

**问题二：`_truncate_state_fields` 无条件 pop `agent.scroll`，连带抹掉压缩摘要**
- 当前 `agent.scroll.continuation_summary = None`、`agent.state.summary = ''`。
- 宿主 `agents/command_handler.py:579-597` 的 `_stored_scroll_summary_text()` 优先读
  `agent.scroll.continuation_summary`（dict），为空才回退到 context 中带
  `has_compressed_summary` 的消息，都没有才输出「**No Continuation Summary**」。
- 宿主 `agents/context/scroll/manager.py:1318-1339` 自带 `_source_backed_previous_summary()`：
  用摘要的 `covered_seq` 校验对应 history 是否仍持久，证据被抹则自行丢弃摘要并重建。
- 插件 `session_ops.py:396-424` 的 `_truncate_state_fields` 每次抹除都
  `agent.pop("scroll", None)` 且 `state["agent"]["state"]["summary"] = ""`。
  当初清 `summary` 是为防被抹除历史从摘要回流模型（副本实验确认），但 pop 整个 `scroll`
  绕过了宿主自带的 provenance 校验，直接删除了 `/compact` 生成的 `continuation_summary`。
- 结论：只需**保留 `scroll.continuation_summary` 字段**，其余 scroll 指针仍按原逻辑清空让宿主重建，
  摘要有效性交给宿主自身的证据校验；这不会恢复被抹轮次的逐字原文。

## 二、方案设计

### 修复一：纯 UI / 命令 turn 删除不触碰模型 context

在 `erase_and_rewind` step4 之后增加「纯 UI / 命令 turn」判定：

- **正向判据**（仅适用 `include_after=False` 的单轮删除，须同时满足）：
  - 目标 turn 的 user **首条 str text block** 以 `/` 开头（slash 命令，如 `/compact`、
    `/compact_str`）；取首条 str text，不用全 text block 拼接（避免 None/多块污染）；
  - `target_cid` 非空，且不在当前 `agent.state.context` 的 user 消息 cid 集合中
    （`cid=None` 不得走此分支，防止真实轮绕过 context 截断）。
- **命中后的行为**：
  - 继续完成 event_log 删除 + `rebuild_projections`（物理抹除 transcript 与 UI 投影）；
  - **跳过 step6 的 `cut` 定位、跳过 `_truncate_state_fields`、不调用 `replace_runtime_state`**
    （模型 context 与 state_json 原样保留，摘要不受影响）；
  - 返回成功，`erased_turns=[target_turn]`，`rewound_text`/`rewound_content` 从 transcript 原文取。
- **`include_after=True`（rewind/regen）绝不走纯 UI 分支**（两路交叉复审 BLOCKER）：
  - 对抹除范围 `erase_turns` 内所有 user 的 `client_message_id` 与 context cid 求交，
    任一命中即取**最早下标** `cut = min(hits)`、`ctx_end = len(ctx)`，走正常截断 +
    `_truncate_state_fields` + `replace_runtime_state`；
  - 无命中则 `cut=None` 显式报「client id 缺失」中止，零删除，禁止删掉后续真实轮的
    event 却把被抹轮留在模型 context 中（掩耳盗铃）。
- **未命中时维持现状**：真实对话轮若 `target_cid` 不在 context（被压缩摘出），仍显式报
  「client id 缺失」中止，不猜下标。

### 修复二：抹除时保留 `scroll.continuation_summary`

`_truncate_state_fields`：

- 读取当前 `agent.scroll.continuation_summary`（若为 dict）；
- 仍 `agent.pop("scroll", None)` 清掉 `persisted_ids` / `seq_by_id` / `model_turn_seq` 等
  指向被抹 turn 的陈旧指针，让宿主重建；
- 若原 `continuation_summary` 为 dict，重建 `agent.scroll = {"continuation_summary": <原值>}`；
  有效性由宿主 `_source_backed_previous_summary()` 按 `covered_seq` 判断；
- `middle_context.qwenpaw_auto_memory_turn_state` 与 `reply_context.reply_id` 清理不变；
- `agent.state.summary` 处置见下方「选项 B」。

## 三、`agent.state.summary` 处置：采用选项 B（作者拍板）

作者裁定：**`agent.state.summary` 必须保留，绝不可清空**。`/compact` 之后之前的上下文都被驱逐，
`agent.state.summary` 是唯一完整保留被驱逐上下文的摘要，清空它会永久丢失信息并引入灾难；
原先「防 stale summary 注入模型」的收益远不能抵消这一代价。

`_truncate_state_fields` 不再写 `summary = ""`。注意宿主 `rebuild_projections` 会从最后一个
`runtime.committed` revision 恢复 `session_runtime.state_json`（分段实测：直接改 state_json
而不写 revision 会被 rebuild 覆盖），而抹除内核 step8 只删带 turn_id 的 event、
保留 `turn_id=NULL` 的 `runtime.committed`，因此删除前的最新摘要 revision 会被正常恢复并
由 step10 `replace_runtime_state` 写回。真实副本回归（用宿主 `replace_runtime_state` 注入
非空摘要与 dict `continuation_summary`）确认两种抹除路径下双摘要均完整保留。

**已丢失摘要的恢复探查（只读）**：目标 fork 会话在 `history.db`（51122 行）中 0 行，
transcript 的 `content_objects` 中所有历史 state 快照的 `continuation_summary` 均为空，
`checkpoints` 仅为 git shadow——已丢失的那份 `/compact` 摘要无归档可恢复，本次修复只对
后续抹除生效。

## 四、明确不改的范围

- 不改抹除内核 step4（按 turn 反查 user 原文与 cid）、step5（删 event → rebuild 顺序）。
- 不引入 `created_at` / `turn_seq` 相对位移、不引入文本相似度猜测。
- 不对「真实对话轮已被压缩摘出 context」放行（仍显式中止）。
- 不恢复或补写已丢失的历史摘要数据；本次只对后续抹除生效。

## 五、测试与验证计划

- 单测：
  - 纯 UI / 命令 turn（`/compact` `/compact_str`）命中后不调 `replace_runtime_state`、
    不调 `_truncate_state_fields`，但完成 event 删除与 rebuild；
  - 真实对话轮 cid 不在 context 仍报「client id 缺失」；
  - `_truncate_state_fields` 保留 `agent.state.summary` 与 dict 形态 `scroll.continuation_summary`，
    清除其余 scroll 指针；`AgentState.model_validate` 守门仍通过。
- 副本库回归：复制 `40c949e4...db` 到临时目录，用宿主 `replace_runtime_state` 注入非空
  `agent.state.summary` 与 dict `continuation_summary`；对 `/compact_str` 气泡跑删除，核对
  transcript_turns 少 1、context 与整个 scroll 原样；对真实 turn 跑删除，核对 context 正确
  截断、双摘要均保留、仅清其余 scroll 指针。
- 真机确认：热装后在目标会话刷新页面，点 `/compact_str` 删除按钮确认不再报错，再点
  `/compact_str` 命令确认摘要显示符合预期。

## 六、实施顺序

1. 作者拍板 `agent.state.summary` 选项 B（已拍板）。
2. `session_ops.py` 修复一与修复二。
3. 补单测 + 副本回归。
4. 打包热装 + 真机确认（不 commit）。

---

*代码/公开文档统一用「作者」。*
