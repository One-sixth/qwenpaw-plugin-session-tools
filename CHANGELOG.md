# Changelog

本文件记录 qwenpaw-plugin-session-tools 的所有重要变更。

## [2.12.6] - 2026-12-22

### Fixed（压缩边界显式护栏）
- 痛点：纯展示分支的「`/` 开头 + cid 不在 context」分不清「当前窗口内的命令气泡」和「压缩前已被摘出 context 的旧命令气泡」。副本实测把压缩边界前的 `legacy:9` 伪装成 `/compact` 后回退，成功抹除 7 个 turn、context 8→1，压缩摘要仍声称覆盖这些已删内容。
- 修法：`erase_and_rewind` step6a 加显式边界闸——用当前 context 带 cid 的真实轮反查 transcript，同 cid 多 turn 取最新（对齐宿主 regenerate 复用 cid 时按 `created_at DESC` 取最新），再跨 cid 取最小 `turn_seq` 作当前窗口起点；目标在边界之前或边界无法确定时显式中止、零删除。delete / rewind / regen 与纯展示分支共用该闸，不引入时间字段、不猜下标。
- 两轮无上下文复审由 CONCERNS 收敛到 SAFE（修正同 cid 取 min 放宽边界的窄场景），真实副本越界反例与三个正例回归、针对性单测通过。

## [2.12.5] - 2026-12-22

### Fixed（纯展示条目支持回退与重新生成）
- 痛点：2.12.4 中 `/compact`、`/compact_str`、`/history` 等纯 UI 命令气泡的「删除」已生效，但「回退」「重新生成」仍报「无法在模型 context 中定位目标 user 消息（client id 缺失）」并中止、零删除。
- 根因：回退/重新生成走 `include_after=True` 范围抹除，step6 仅当抹除范围内有真实轮 cid 命中 context 才计算截断点；当纯展示条目位于末尾、其后没有真实轮留在 context 时，命中为空被误判成定位失败。
- 修法：把纯展示判据（目标 user 首条 text block 以 `/` 开头、cid 非空且不在 context）上提供两条路径共用；范围抹除命中为空且目标为纯展示条目时允许跳过 context 截断，只删 event + rebuild。只要范围内有任一真实轮命中 context 仍强制真截断；非命令条目命中为空继续显式报错中止。`plugin.py` 与前端零改动，regen 成功后仍按原语义重发目标命令原文。
- 无上下文复审 SAFE，真实副本三场景回归与针对性单测通过。

## [2.12.4] - 2026-12-22

### Fixed（纯 UI 气泡删除与压缩摘要保留）
- 痛点：在 fork 会话删 `/compact`、`/compact_str` 等纯 UI 命令气泡时报「无法在模型 context 中定位目标 user 消息（client id 缺失）」；删真实回合后 `/compact_str` 变成「No Continuation Summary」，压缩摘要丢失。
- 抹除内核区分单轮删除与范围回退：仅 `include_after=False` 且目标 user 首条 str text block 以 `/` 开头、cid 非空且不在 context 时，判定为从不进模型 context 的命令气泡，只删 transcript 投影、跳过 context 截断与 state 替换；`include_after=True` 对抹除范围所有 user cid 与 context 求交，任一命中即真截断，无命中则显式中止，杜绝删掉真实轮 event 却把被抹轮留在 context。
- `agent.state.summary` 绝不清空（`/compact` 驱逐旧 context 后它是唯一完整的被驱逐上下文摘要），同时保留 dict 形态 `scroll.continuation_summary`（其余 scroll 陈旧指针仍清掉让宿主重建，摘要有效性由宿主按 `covered_seq` 校验证据）。
- 两路交叉复审同指一个 BLOCKER（命令 turn 起点回退漏截断 context）已修净；真实副本三场景回归与新增针对性单测通过。已丢失的历史摘要无归档可恢复，本修复只对后续抹除生效。

## [2.12.3] - 2026-12-22

### Fixed（legacy 老会话气泡按钮消息定位）
- 痛点：`legacy:N` 迁移轮次的 client id 藏在气泡 `metadata.metadata` 嵌套层，turn_id 形如 `legacy:11`；前端只读顶层 cid 与 `client:` 前缀，四个按钮全部报「找不到消息 ID」，后端抹除内核 step1 也不认 `legacy:N`。
- 前端 `getLocator(ctx)` 返回 `{client_message_id, turn_id}`：补读嵌套 cid，turn_id 原样上传，两键至少一个即放行；cid 与 turn_id 统一去空白并剥 `client:` 前缀，四按钮参数与后端逐一对齐。
- 后端 4 端点补 `turn_id`（regen 保持 `regen_client_id`），按端点放宽 400 校验；`erase_and_rewind` step1 两键归属校验 + 复用 `seq_by_turn` 判存在，抹除内核 step4/6 不变。
- 查看消息共享同一归属校验，两键一致时按 `turn_id + ordinal==0` 取该 turn 首条 user；分页上限提至 1000 页、耗尽显式 409（长会话 257 页实测此前必然 404）。
- 边界：压缩前或已摘出 context 的轮次仍显式中止，不猜下标；不引入时间换算或文本匹配。方案两路复审与实施后两路交叉复审逐条抽验收敛。

## [2.12.2] - 2026-12-19

### Added（slash `/regen` 发信后自动刷新页面）
- 后端 stage2 发信后（`stream_query` drain 结束，不管成功/Failed/异常）推一条特殊气泡 `[SessionTools刷新]\nchat_id=<真 UUID>`（sticky），仿 process-tools/agent-tools 的通知气泡驱动刷新机制；chat_id 用宿主 `find_chat_matches` 从 session_id 反查，反查失败写 `unknown`（不降级 session_id）。
- 没走到发信的路径（idle 超时/ack 后新消息/抹除失败/提示词空）不推刷新气泡。
- **消费语义（作者最终定稿）**：气泡写按会话 channel `stq:<chat_id>`；前端 5s 探测只对当前会话 channel 做 `take` 消费（读走即移除），各页面只取自己会话的、互不抢（全局单 channel 会被先 take 的非目标页面抢走致目标页刷不了，已放弃）。凡识别专用头部按尾行 chat_id 判断是否当前会话——是才 reload，否则静默丢掉。其他插件通知在真实 sid 下、本探针不读不消费；天然幂等，无残留气泡、不会“莫名其妙多一次刷新”。store 超时：60s 未取自动清除、500 条上限丢最旧。
- 前端 `frontend/index.js` 独立探针 IIFE：单次闸 + reload 前 URL 复核；`document.hidden` 页面后台时暂停轮询、回前台 `visibilitychange` 立刻补一次；标识与 process-tools(qpt)/agent-tools(qat) 全分开。宿主 UI 按真实 sid 取，取不到专用 channel → 无 toast 副作用。
- 两路对抗复审（E=CONCERNS、F=BLOCKER）；F 的 BLOCKER（reload+return 早于 seen 落盘循环刷新）促使改用消费语义（take 读走即删），从根上消除，sessionStorage/saveSeen 全删。三条“不推”路径补测试。
- 新增 `test_regen_stage2.py` 相关测试；真实副本 E2E 验证「两条写同一 channel / 一次 take 全消费 / 再 take 为空无残留」通过。


## [2.12.1] - 2026-12-19

### Fixed（slash 命令目标选择对齐 context，修复压缩后回退失败）
- 🔴 `/rewind` / `/regen` 原从 transcript 全历史倒数选目标，但抹除内核 step6 按 cid 在**当前压缩后 context** 找截断点。
  上下文压缩后 transcript 旧消息的 cid 已不在 context 中 → `/rewind 1/2` 报「client id 缺失」。
- 新增 `list_context_user_rounds()`：从 `session_runtime.state_json` 的 context 里列出带 cid 的 user 消息（旧→新，自动排除压缩摘要那条无 cid 的 user）。
  `/rewind N` 从 context 倒数第 N 条选目标、`/regen` 取 context 最后一条，两者都传 `client_message_id` 给内核，与气泡按钮口径一致。
- `/rewind N` 超出 context 可回退轮次时，明确提示「更早的轮次已被上下文压缩，无法精确回退」，并列出当前可回退轮次（最近优先），不再报难懂的「client id 缺失」。
- `/regen` 原 `last_user_content`（transcript 最后 user）改为 context 选择；plugin.py 移除该 import（helper 本身保留、测试仍覆盖）。
- 真实验证：压缩后 context 只剩 1 条真实 user，`/rewind 1` 正确选中它、`/rewind 2/3` 正确提示已被压缩。63 passed。



### Fixed（slash `/regen` 后端两段式，修复抹除后重发卡死）
- 真机 `/regen` 抹除成功后用 `replace_input` 在当前 slash turn 重发 → `transcript turn does not exist` / `event idempotency conflict`，输出半截卡死、刷新后 user 提问消失。
- 改为后端两段式：handler 打包命令（target cid + 提示词）+ 回 ack；后台 task 轮询 `session_idle`（带 session 过滤，避免别的会话误挡）→ 抹除目标及之后 → 全新 client id 新请求重新生成，不依赖前端。
- 失败兜底走 `send_text`（`send_event` 会把错误文本静默丢弃）；drain 逐项检查 `AgentResponse.status`，Failed/Cancelled 也发可见提示（宿主把它们 yield 而非抛异常，不查会静默丢消息）。
- 抹除前复核 target 仍是 context 末条 user，ack 后若有新消息则放弃抹除并提示，避免 `include_after` 误删用户新消息。
- 新增 `test_regen_stage2.py` 覆盖新路径与两条 HIGH；真实副本 E2E 验证 idle 三态/跨会话隔离/两 HIGH 修复通过。



## [2.12.0] - 2026-12-19

### Changed（定位键统一为 client_message_id，全面废弃 original_id + 砍掉 legacy）
- 🔴 定位键只认 `client_message_id`（= turn_id 剥 `client:` 前缀的裸 uuid，user 消息发送时前端即写入）。
  `original_id` 由服务端回填、新消息刚到达时尚未就绪（用户实测必须刷新才出现），已全面废弃。
- 🔴 根因实证：宿主 `find_turn_for_message` 只接受 `message_id` / `client_message_id` 两参数，
  无 `turn_id` 参数；`turn_id` 本质是 `client:` + 裸 uuid，前端助手气泡从 turn_id 剥前缀归一化。
  client id 的 `ORDER BY created_at DESC LIMIT 1` 天然符合重发"截在最后一次"语义。
- 🔴 legacy JSON 路径整体砍掉：老会话已全量迁移（实测 310 个迁移 / 74 个未迁含早期时间戳、
  sub-* 子会话、wechat/wecom 通道）。删 `SessionOperator` / `SessionChangedError` /
  `session_file_exists` / `sanitize_filename` / `_ensure_operator` / `_locate_message` 及全部 legacy 分支。
- 四按钮（rewind/delete/regen/inspect）+ 四 HTTP 端点 + slash 命令统一走 client id；
  `get_message_from_transcript` 删 original_id 匹配分支，只按 client id 检索。
- 测试同步改为纯 client id，无未通过；覆盖率随死代码清理上升。


## [2.11.0] - 2026-12-18

### Changed（重大架构变更：抹除式历史回退，取代 P2 掩耳盗铃遮蔽）
- 🔴 根因：P2 逻辑遮蔽只造遮蔽 turn 改 UI 展示、**不改模型 context**——旧问答仍完整留在
  `session_runtime.state_json` 的 `agent.state.context`，`SessionLoadHook` 每请求读它 → 模型仍看旧回复（掩耳盗铃）。
- 🔴 新增统一内核 `erase_and_rewind()`（session_ops.py）：在 `catalog._lease` + `store._transaction()`（RLock + BEGIN IMMEDIATE，可重入）内——
  `find_turn_for_message`（助手 msg id 也能定位，绕开助手气泡 regen 的 409）→ 无 running turn 检查 →
  删 `projection_turn_usage`（FK 依赖）→ 按 turn_id 删 `event_log`（保留 session.created/runtime.committed）→
  `rebuild_projections` 重建全部投影 → **最后** `replace_runtime_state` 真截断 context + 清 summary/scroll/reply_id/auto_memory。
  顺序经副本实验坐实：先截断再 rebuild 会被 revision 覆盖（复写）。
- 🔴 三入口（http_regen/rewind/delete）+ SDK slash regen/rewind 全走内核；regen 不再返回 `regenerate_from`
  （前端走普通重发，新回复追加为最新轮）；delete 从 context 挖掉该轮、regen/rewind 截断到目标之前。
- **彻底移除回退路径**（作者要求，官方遮蔽有 bug）：删除 P2 遮蔽 helper
  （`rewind_or_delete_in_transcript`/`make_mask_turn_id`/`is_last_turn`）与 P0 官方契约回退分支
  （`regen_target_from_transcript`/`regen_content_by_client_id`/`regenerate_from`）；无开关、无双分支。
  legacy 老会话 regen 也改物理删 JSON（不走官方遮蔽契约）。
- 4 路子 agent 复审（技术风险/context/完整性/源码对照）+ 主会话副本实验 + 内核 e2e（regen/rewind/delete/助手id 四场景）
  验证：context 28→26 真回退、summary/scroll/reply_id/auto_memory 全清、session.created 保留、integrity ok。
- 新增内核防御分支、content 清洗、state 字段清理的单元测试，测试套件无未通过。
- 🔴 四路子 agent 对抗复审（代码/数据库取证/宿主源码/端到端）后修复（逐条抽验，非盲信）：
  - **delete 中间轮过度截断**（3 路实锤）：`ctx[:cut]` 会把目标之后所有轮从模型 context 砍掉（反向掩耳盗铃）→
    抽 `_split_context_for_erase()`：delete 用 `ctx[:cut]+ctx[ctx_end:]` 挖单轮保留后续，regen/rewind 仍截断到目标前。
    副本复验 delete 中间轮 28→26 只挖目标轮、后续 10 轮全保留；4 个守门测试。
  - **cut 正向首匹配**：改反向末匹配，对齐官方 `console_turn_state.py:104`（client id 重复时不多删）。
  - **running 终态漏 `turn.excluded`**：加入终态集合（checkpoint restore 会写，否则误判未完成而阻断抹除）。
  - **state 字段静默兜底**：`_truncate_state_fields` 结构异常改显式抛错（禁止静默兜底）。
  - 🔴 **真机 reply_id=None 崩溃**（用户实测 rewind 后追问报 `UNKNOWN_AGENT_ERROR`）：抹除时把
    `reply_context.reply_id` 设为 None，但 ReplyContext.reply_id 是必填 str（default_factory），
    `AgentState.model_validate` 抛 string_type → 会话加载失败。改为**删键**让 default_factory 补新 id。
    新增守门测试直接跑 `AgentState.model_validate`；已用官方 replace_runtime_state 修复受损会话
    （备份 `.bak-replyid-fix`，AgentState reload OK、context 完整、integrity ok）。
  - 🔴 **查看消息按钮失效**（用户实测第二按钮损坏）：`http_get_message` 完全依赖 sessions/*.json，
    新会话无 JSON → 必然失败。新增 `get_message_from_transcript()`：分页遍历 `catalog.get_page`（limit≤100，
    按 next_before 游标翻页），按 original_id（`m.id`/`metadata.original_id` 同值）或 created_at 渐进窗口
    （naive UTC 统一时区）定位，返回 `Message.model_dump` 完整 JSON。端点加 legacy 分流。真实 fork 会话
    实测三方式定位全命中、翻页命中早期消息；+5 测试。
  - **定位简化（作者确认：老会话气泡也有 original_id/turn_id，彻底移除时间定位）**：
    前端 4 按钮（rewind/delete/regen/inspect）去掉 created_at 死区拦截、completed_at 强制校验、role 过滤与
    created_at 传参，只按 original_id 定位；属性未就绪（问答后立刻点击）提示再次点击/刷新。
    后端 `_locate_message`/4 端点签名只留 original_id，`get_message_from_transcript` 签名只剩 original_id；
    删除整套时间定位 machinery：`TIME_MATCH_TIERS`/`RANGE_END_TOLERANCE`/`_parse_timestamp`/
    `_find_assistant_by_range`/`find_message_by_created_at`（session_ops.py），legacy 分支也只用 original_id。
    清理 43 个时间定位测试 + 死 helper（make_msg/make_old_msg/LOCAL_TZ/getBubbleRole）。
    真实 catalog 实测 user/助手/翻页消息全命中。
  - 已知可接受残留：`conversation_history`/history.db 的 recall 层仍含被抹原文（非自动注入模型，仅 FTS 检索可见）。
  - 待真机验证：slash 抹除模式下是否因 running 检查自锁（静态追链未证实）。




## [2.10.2] - 2026-12-18

### Fixed（slash regen 的 ContentBlock 构造）
- 🔴 真机 `/regen` 报 `❌ ContentBlock`：transcript 的 `TextContent.model_dump` 含宿主内部字段
  （delta/index/status/object/msg_id），SDK `ContentBlock(**b)` 不接受。
  `last_user_content()` 返回前按白名单过滤，只留 SDK 接受的字段。新增 1 个测试（93 passed）。


## [2.10.1] - 2026-12-18

### Fixed（slash 参数含命令前缀）
- 🔴 SDK 实测：slash handler 收到的 `args` 是整条命令（如 `/noreply hello`），非纯参数。
  新增 `strip_slash_command_prefix()`（session_ops.py）剥离 `/name` 前缀，rewind/noreply 参数解析修正。
  真机验证 `/noreply` 写入的正文从"/noreply xxx"修正为纯文本"xxx"。
- 新增 2 个参数解析测试。92 passed / 0 failed。


## [2.10.0] - 2026-12-18

### slash 命令完整功能（支持非 console 通道）
- 🔴 slash 从"提示用按钮"的降级版改为**完整实现**，服务于 wechat/wecom 等非 console 通道
  （HTTP 端点固定 console，非 console 只能靠 slash）：
  - `/rewind [N]`：用 `ctx.identity` 的真实 user_id/channel/session_id + `ctx.workspace_ops`
    拿目录，自建 TranscriptCatalog；新会话定位倒数第 N 条 user → P2 逻辑遮蔽，legacy 走 JSON rollback。
  - `/regen`：取最后 user 原文（含附件）→ 遮蔽旧轮 → `CommandResult(replace_input)` 重发。
    非 console 通道不能走原生契约（`prepare_console_regeneration` 硬校验 channel=="console"），
    故统一用"遮蔽 + replace_input"，对所有通道通用。
  - `/noreply`：把用户消息写入 transcript（catalog.start_turn/upsert_message/finish_turn）
    或 legacy JSON，不触发 agent 回复。
- 新增 `last_user_content()` helper（session_ops.py）。命令名用工厂函数绑定
  （CommandContext 无 `command` 字段，旧降级版的 `ctx.command` 是隐性 bug）。
- 静态检查 compatible；测试 90 passed / 0 failed。


## [2.9.0] - 2026-12-18

### 纯 QwenPaw 2.3.1 SDK（移除旧版兼容）
- 🔴 按"2.3.1 是大更新、无需兼容旧版"的决定，**移除插件里全部旧 PluginApi 兼容路径**：
  - `plugin.json` 新增 `sdk: {version: "1.2.0", capabilities: [commands, logging, storage, config, messages]}`；
    宿主据此向 `register()` 传 PluginContext（而非旧 PluginApi）。
  - `register()` 改为纯 SDK：`context.register_command(CommandSpec)` 注册 slash（CommandResult 语义，
    辅助入口提示用气泡按钮）+ `context._api.register_http_router` 注册核心 HTTP 端点。
  - 删除 3 个旧 slash handler（`_handle_rewind/regen/noreply_slash`）及其孤儿 import
    （`Msg`/`TextBlock`/`PluginApi`）。旧版 `register_slash_command` 分支彻底移除。
- SDK 静态检查：`qwenpaw.plugins.check` → `compatibility: compatible`（sdk_version 1.2.0 合法）；
  3 处 private-import/private-context（`get_agent_for_request`/`_api`/`SafeJSONSession`）为换皮不换骨既定基线，预期告警不拒载。
- 测试：90 passed / 0 failed。


## [2.8.0] - 2026-12-18

### 全面适配 QwenPaw 2.3.1（P1/P2/P3）
- 🔴 **P1 fork 全面下线**：删除 `_handle_fork_slash`、`http_fork` 端点、slash 注册、
  `SessionOperator.fork()` + 三步修复（`_copy_history_rows`/`_remap_scroll_index`）、
  前端 `makeForkButton` + 两处按钮注册、413 行 fork 测试、`scripts/drill_real_db.py`、
  README/plugin.json fork 文案。分叉改用 QwenPaw 原生 Turn fork。测试 100→87（保留功能不回退）。
- 🔴 **P2 rewind/delete/旧气泡 regen 改走 transcript**：新会话（无 `sessions/*.json`）不再 500。
  逻辑遮蔽方案（实测可行）：给目标 turn 造轻量遮蔽者（`start_turn(replaces_turn_id=...)`
  + `finish_turn(completed)`），UI 隐藏目标而事实保留、可逆、幂等。
  - rewind：遮蔽目标及之后所有 turn，返回用户原文回填输入框
  - delete：遮蔽目标单 turn（一轮=user+assistant+tools）
  - 旧气泡 regen：先遮蔽旧轮再普通重发（官方只认最后一轮的 context 回退，旧轮 context 不回退是边界）
  - legacy 老会话仍走原 JSON 路径
  - 新增 `rewind_or_delete_in_transcript` / `is_last_turn` / `make_mask_turn_id` helper
- 🟠 **P3 SDK 双兼容就绪**：`register()` 自动识别 PluginApi（旧）/PluginContext（新 SDK），
  两条路径都注册 HTTP router；新 SDK 的 slash 用 CommandSpec + CommandResult 诚实降级提示。
  `qwenpaw_version.min` 2.0.0→2.3.1。**plugin.json 暂不加 sdk 字段**（当前宿主走旧 API 工作正常，
  保留 SDK 路径代码供宿主升级时启用）。
- 边角清理：删除孤儿 import（plugin.py:sanitize_filename、session_ops.py:asyncio/sqlite3）、过时注释。
- 测试：90 passed / 0 failed。


## [2.7.2] - 2026-12-18

### Fixed（🔴 regen 空 content → MODEL_EXECUTION_ERROR）
- 🔴 **根因**：新会话 regen 时，`getRegenContent()` 只读 `ctx.data.input[0].content`，点助手气泡时
  input 为空 → 返回 null → 后端见有 `regen_client_id` 就走 `rewind_text=""` 分支不查库 →
  空 content 送进模型 → 宿主 no-text debounce 吞掉 → "The model returned an empty answer" /
  `MODEL_EXECUTION_ERROR`。实测第一次 regen 起就存在（user text block `text=''`）。
- 🔴 **修法**：后端 content 优先级改为「前端 regen_content → 按 client id 从 transcript 公开 API
  反查完整 content blocks → rewind_text 纯文本兜底」；全空则报 409，绝不送空输入。
  新增 `regen_content_by_client_id()`（走 catalog.get_page，按 `qwenpaw_client_message_id`
  匹配 user 消息，取 content blocks，不碰私有 _conn）。前端不变（助手气泡本就不传 content，
  后端现在能自己查到原文）。
- 新增 3 个 helper 测试（命中/角色过滤/异常降级），共 100 passed / 0 failed。


## [2.7.1] - 2026-12-18

### Added（跳过确认开关，供自动化/受控环境）
- 🟠 破坏性操作（regen/rewind/fork/delete）的 `confirm()` 二次确认可通过"环境变量"关闭：
  `confirmAction()` 包装 4 处确认，开关为真时直接放行、不弹框。
- 开关读取来源（任一为真即生效）：`window.SESSION_TOOLS_SKIP_CONFIRM`、
  `window.__ENV__.SESSION_TOOLS_SKIP_CONFIRM`、`localStorage SessionTools.skipConfirm='true'`、
  URL 参数 `?st_skip_confirm=1`。默认行为不变（仍弹确认）。


## [2.7.0] - 2026-12-17

### Changed（P0：regen 走 QwenPaw 2.3.1 原生契约 qwenpaw_regenerate_from）
- 🔴 **regen 不再删会话消息**：`/regen` 去掉 `op._update_content()`（旧模型删 JSON 后重发），
  改为返回 `regenerate_from`，前端 POST `/console/chat` 带顶层
  `request_context.qwenpaw_regenerate_from`。宿主在 SESSION_LOAD 阶段内存回退 context，
  并用 `replaces_turn_id`/`superseded_at` 遮蔽旧轮——修复"模型上下文已清、UI 仍显示旧消息"。
- 🔴 **新会话可用**：v2.3.1 新会话无 `sessions/*.json`，旧 `/regen` 必抛 `AgentStateError`。
  新增分支用前端用户气泡自带 `metadata.qwenpaw_client_message_id`（实测与 context 一致）
  作为定位键 + 气泡 content 回灌，不碰 JSON、不查 transcript。
- 🟠 **定位形态写死**：client id 用裸字符串（prepare 字符串分支）；legacy 用
  `{"message_id": <context user id>}`（dict 分支）；禁用 `{"client_message_id":...}`（prepare 不认）。
- 🟠 **两类气泡都可定位（作者实测发现）**：用户气泡取 `input[0].metadata.qwenpaw_client_message_id`；
  助手气泡取 `output[0].metadata.qwenpaw_transcript_position.turn_id`（形如 `client:<uuid>`，去掉前缀即本轮 user client id）。
  实测该值 == context 最后 user 的 client id == prepare 匹配值（MATCH=True）。助手气泡 regen 不再依赖 catalog 兜底。
- 🟠 **配套**：`channel` 用解析结果断言 == "console"；停流传真实 user_id；
  client id fallback 保留 crypto.randomUUID。
- ⚠️ **范围**：只覆盖最后一轮 regen（官方只认最后 user turn）；旧气泡 regen 走兜底/提示。
  新会话附件暂简化为纯文本回灌（用户确认）。三层交叉复审 + 抽验后实施。


## [2.6.5] - 2026-11-29

### Fixed（多路复审 → 逐条抽验后采纳，附件边界形态补全）
- 🔴 **英文提示形态无法重建**：宿主 `message_processing.py:134` 在英文配置下产出
  `User uploaded a file "x", downloaded to <path>`，旧正则只认中文/system-reminder，
  附件静默丢失。正则加英文分支。
- 🟠 **中文带引号文件名漏配**：宿主带 name 时产出 `用户上传文件 "名"，已经下载到 ...`，
  旧正则不容纳引号文件名 → 漏配。正则加 `(?:\s+"[^"]*")?`。
- 🟠 **路径含空格被截断**：`(\S+?)` 在空格处截断 → 路径错误。改为 `(.+?)` 取到行尾。
- 🟠 **image(source.url) 被原样保留后遭宿主丢弃**：宿主 image 分支只读顶层
  image_url，不读 source.url。现按 source.url 重建。
- 🟠 **data(url) 与占位符重复生成两个附件块**：去重 key 的 URL 先归一化
  （解码/去 file:// 前缀/去前导 //统一分隔符），避免 /C:/ 与 C:/ 判成两个。
- 🟠 **扩展名分型集合不全**：image 补 heic/heif/avif/tif/ico，video 补 m4v/mpeg/
  mpg/flv/3gp，audio 补 opus/wma/aiff/amr（对齐宿主支持）。
- 🟠 **regen 缺 client_message_id**：新消息无 turn_state（真实会话实锤）；
  sendBody 的 input[0] 补 `metadata.qwenpaw_client_message_id`（crypto.randomUUID），
  与网页发送对齐。
- 无标识块不去重（防误删）；尾点剥离限定 system-reminder 形态。

### Added
- 🧪 测试 82 → 87：英文/带引号中文/空格路径/image source.url/去重各一例（均用真实宿主形态）。

### Notes
- 文档路过期描述已修：README 附件回灌说明、get_user_content docstring、测试命名。
- 另两路（wire/卫生）零 HIGH；未 commit、临时产物遗留按规约不动/已记。

## [2.6.4] - 2026-11-29

### Fixed（网页发送 vs API 发送差异）
- 🔴 **图片 regen 后模型看不到**：宿主网页发送路径 `ri()` 按 MIME 分型——图片
  是 `type:image`+`image_url`、视频/音频各有字段，其余才是 `type:file`。
  v2.6.3 把所有附件一律重建为 `type:file`，而宿主 file 分支把 media_type
  硬编码成 `application/octet-stream`（模型认不出图像），image 分支才会用
  mimetypes 猜出 `image/jpeg`。改为按扩展名分型重建：图片→image 块、
  视频→video、音频→audio、其余→file，与网页发送完全一致。
- 去重 key 覆盖 image_url / video_url / audio data 字段。

### Added
- 🧪 测试仍 82：两个真实会话图片夹具预期由 file 块改为 image 块。

## [2.6.3] - 2026-11-29

### Fixed（真实会话取证 → 附件回灌彻底重写）
- 🔴 **附件修复此前对该版本实际无效**：真实会话（chat `ae9465d0-...`）取证发现
  QwenPaw 2.3 把上传附件以 `type:data`(base64) 内联在 content、旁边配一句
  「用户上传文件，已经下载到 C:\...\media\<uuid>_<name>」文本占位符，
  **metadata 里没有** `qwenpaw_original_user_content`（v2.6.2 依赖它，故失效）。
  原样回灌的 data 块被宿主 `_request_input_to_msgs` 丢弃（无 data 分支），
  只剩文本占位符 → 界面看不到附件、模型读不到文件。
- 🛠️ **重写 `get_user_content`**：从文本占位符提取已上传媒体路径，重建
  `type:file` + `file_url`(本地路径) + `file_name`(去 uuid 前缀) 块；宿主
  `_ensure_url_scheme` 自动把本地路径拼成 `file://`，**无需重新上传**、文件不重复。
  data 块（无 url 的 base64）跳过不回灌；文本占位符不再当用户输入发给模型；
  metadata 原始块形态仍优先兼容；去重防 data 块与占位符重复生成。
- ⚠️ 撤销 v2.5.9 的 `file_name→filename` 归一化：宿主 file 分支读的是 `file_name`。

### Added
- 🧪 测试 79 → 82：新增真实会话形态夹具（idx14 data+占位符、idx16 纯占位符、
  system-reminder file:/// URL 编码），均断言重建出正确的 `file_name`/`file_url`。

## [2.6.2] - 2026-11-29

### Fixed（四路最终交叉复审 → 逐条抽验后采纳）
- 🔴 **H1 附件回灌读错数据源（严重）**：宿主把用户上传的原始 content（含 file/image
  块）存进 `metadata.qwenpaw_original_user_content`，`content` 里只剩 `<system-reminder>`
  与「已下载到...」文本占位符。旧 `get_user_content` 只读 `content` → 附件全丢，
  且把系统提示当用户输入回灌。改为优先读 metadata 原始块、回退 content；
  测试夹具改为真实会话形态，并新增无 metadata 回退测试。
- 🔐 **M1 身份加固扩展到所有端点**：`_resolve_identity` 原先只用于 regen，现补齐
  rewind / fork / delete / get_message / session_info，统一从宿主 ChatSpec 解析真实身份。

### Notes
- 复审 M2（无过滤回退跨用户歧义）、L1（client_message_id 缺失）为非阻塞边界，记录不改。
- 文档路 M1/L1/L2 已修：README 按钮表两处写反、前端注释过期、MEMORY 头部人工时间戳删除。
- 测试 78 → 79。

## [2.6.1] - 2026-11-29

### Added
- 🔄 **用户气泡也加入 regen 按钮**：用户消息气泡（`chat.requestActions.add()`）
  新增 🔄，与助手气泡共用同一 `http_regen` 端点。用户气泡点按时 `role="user"`，
  后端从该位置往前找用户消息，命中的就是它自己，回灌其文本 + 完整附件后
  重新生成——无需改后端。confirm 文案改为对两类气泡都准确的表述。

### Notes
- 纯前端 + 文档改动，测试仍 78 例。

## [2.6.0] - 2026-11-29

### Added / Fixed（M2 加固）
- 🔐 **身份不再靠前端兜底**：前端 `window.currentUserId` / `currentChannel` 已废弃、
  恒返回 default/console。新增 `session_ops.resolve_identity()`：从宿主 ChatManager
  的 ChatSpec 解析真实 `(user_id, channel)`——先带 user_id 过滤查（用户隔离），
  查不到再不带过滤查一次（纠正前端错兜底），未注册则降级请求参数。后端
  `http_regen` 用它解析并回传，前端 `POST /console/chat` 用回传值发送。
- 🧪 测试 73 → 78：新增 `TestResolveIdentity` 5 例（ChatSpec 解析 / 无 chat 降级 /
  错 user_id 重试 / 查询异常降级 / 无 ChatManager）。

### Notes
- **purge 全量清 pending 的副作用（已确认接受）**：多会话并发时，会话 B 的
  回退/删除会清掉会话 A 在途的 `qwenpaw_pending_user_msg_*`；A 的消息仍随 SSE
  写入 session 文件、刷新可恢复，仅可能短暂影响在途气泡显示。不按 alias 精确清
  的原因：宿主 pending key 的 id 是 `[agentId, sessionId]` 或 `[realId, sessionId]`，
  而 realId（`getRealIdForSession`）未暴露给插件，精确清必然漏 realId 导致
  假气泡复活。

## [2.5.9] - 2026-11-29

### Fixed（三路无上下文复审 → 逐条抽验后采纳）
- 🐛 **regen 发送检查 HTTP 响应状态**：原先 fire-and-forget + `.catch` 只捕获网络错误，
  401/409/400 会静默失败（此时用户消息已被 regen 删除）→ 现在 `resp.ok` 为假时
  明确提示状态码，避免「已回退但没发、页面静默刷新」。
- 🐛 **附件 file 块字段名归一化**：宿主 UI 上传写 `file_name`、schema 读 `filename`，
  `get_user_content` 补 `filename = filename or file_name`，避免回灌时文件名
  退化成 URL 末段。

### Notes
- 复审 H1 的「token 来源错误」子项经抽验**驳回**（宿主 `WFe()` 确实挂了
  `getApiToken: go`），仅采纳「缺响应状态检查」部分。
- 复审 M2（`window.currentUserId` / `currentChannel` 恒为兜底值）**暂不改代码**：
  当前 default/console 部署下兜底值正确，宿主未暴露更可靠的身份 API；
  多 user / 多 agent 场景需复检。
- 同步用例 72 → 73；README 安装版本同步 v2.5.9；演练脚本硬编码用户名改 `Path.home()`。

## [2.5.8] - 2026-11-29

### Fixed
- 🐛 **回退/删除后末尾残留"不存在的气泡"**：新版 QwenPaw 会把待发送用户消息按
  多个 id（chat id / session id / realId）分别写 `qwenpaw_pending_user_msg_<id>`，
  旧 purge 只清两个 id，漏掉的 key 在 reload 后复活成气泡。改为枚举两种 storage
  的全部 key，凡 `qwenpaw_pending_user_msg_` 前缀一律清除。
- 🔧 React 内存清理：fiber 遍历上限 4000 → 8000（新版组件树更大）；去掉新版
  无效的 `clearSessionMessages(undefined)` 调用；`setMessages([])` 保留（新版
  语义正确，只清当前会话内存消息）。

### Notes
- 🛡️ **草稿不受影响**：`qwenpaw_chat_input_draft_*`（输入框未发送文本，localStorage
  原生恢复）与 `qwenpaw_pending_new_chat`（新会话 pending composer armed 标志）
  明确不碰——前缀独立，清残留不会丢草稿。
- 纯前端改动，regen / 附件修复（v2.5.7）不变。

## [2.5.7] - 2026-11-29

### Fixed
- 🐛 **regen 在 QwenPaw 2.3+ 只回填不发送**：新版前端 bundle 已无
  `qwenpaw-sender-input` / `qwenpaw-sender-actions-btn` 类名（实测零命中），
  旧 DOM 回填 + 模拟点击方案整体失效。改为 regen 成功后直接 `POST /api/console/chat`
  （官方 SSE 发送接口），绕开不稳定的聊天窗按钮定位；认证沿用 Bearer token +
  `X-Agent-Id` 多 agent 头。
- 🐛 **regen 丢失提问附件**：`http_regen` 原先只回传 `_get_user_text()` 的纯文本，
  前端回填后附件随用户消息删除而丢失。新增 `session_ops.get_user_content()` 提取完整
  content 块（含 `image_url` / `file_url`），通过 `rewound_content` 回传并原样回灌。

### Added
- 🧪 测试 65 → 72 用例：`get_user_content` 覆盖纯文本 / 图片附件 / 文件附件 /
  混合块 / 旧格式 list 包装 / 异常形状安全降级。

### Notes
- 发送走的 `session_id` 与前端 `getCurrentSessionId()`（effective session id）一致，
  不会发错会话；SSE 断连后宿主后台继续 run，页面 reload 经 reconnect 接回。
- 附件沿用会话文件里已上传的 media 路径，无需重新上传。

## [2.5.6] - 2026-11-11

### Added
- 🧬 **fork 后新会话在 scroll 数据库可查父历史（含已压缩驱逐部分）**：修复 fork 继承
  父会话 scroll 簿记导致宿主 `_persist_new` 误判「已持久化」（实际挂父 session_id）
  而全部跳过——fork 会话在 history.db 中零历史行（2026-11-11 调查实锤）。三步组合：
  1. **清持久化判定位**（`SCROLL_PERSIST_KEYS` 7 键）→ 宿主以 fork session_id 重新
     write-through context；
  2. **库行复制**（`_copy_history_rows`，单事务 `BEGIN IMMEDIATE` 原子）→ 父会话全部
     行（含已被压缩驱逐、不在 context 里的历史）挂 fork session_id，fork 后立即可查；
     同步补写 FTS（recall 工具行排除，对齐宿主 history.py `_RECALL_TOOL_NAMES`）；
  3. **index 重映射**（`_remap_scroll_index`）→ 驱逐索引 seq 按「旧→新」对照表换成
     fork 新编号，后续压缩的目录卡片全程自洽。
- 🧪 测试 52 → 61 用例：库行复制/FTS 排除/幂等/映射表、index 重映射、fork 端到端
  （真临时 DB）、降级路径（库缺失/坏表不阻塞 fork）、old fmt 无 scroll 防御。
- 🔧 `scripts/drill_real_db.py`：真库副本演练脚本（回归工具，不动真库）。

### Fixed（三子 agent 交叉复审修复，61 → 65 用例）
- 🛡️ `_remap_scroll_index` 病态数据防御（复审 A P2-1）：lines 短行/非序列/tier 非 list
  跳过不崩，避免单个坏行让重映射中途放弃留下混合态索引。
- 🧪 补真实降级路径覆盖（复审 C P2×2）：表存在但 FTS 虚表缺失 → fork 降级不阻塞；
  重复 dedup_key（脏数据撞 ux_dedup）→ fork 降级不阻塞；测试 schema 对齐真库
  （表级 UNIQUE 改独立 ux_dedup 索引）。
- 📝 复制/重映射失败日志区分（复审 A P3-1）：重映射失败时行已提交、历史仍可查，
  不再误报为「复制失败」；rollback 失败不再掩盖原始异常（P3-2）。
- 📝 README 安装示例 2.5.4 → 2.5.6 + 架构图补 drill 脚本（复审 C P3）。
- 🔧 drill 脚本改 sqlite3 backup API 一致性快照（复审 C P3）：WAL 活跃时 copy2
  三件套可能得到不配套数据页。
- 📝 NULL dedup_key 注释措辞修正（复审 B）：宿主写路径从不产生 NULL dedup_key
  （复审 B 对宿主 10 项假设全部验证成立，零发现）。

### Notes
- 复制失败降级为纯文件 fork（context 部分仍由 write-through 修复），日志 WARNING。
- 依赖宿主 history.db schema（14 列 + external content FTS5），宿主大版本升级
  schema 变更时需同步。真库演练实测 1840 行复制 392ms。

## [2.5.5] - 2026-11-11

### Fixed
- 🐛 **http_get_message 补 `except ValueError → 409`**（对抗复审 P2-1 半属实）：v2.5.3 在
  assistant 分支新增的 ValueError 路径（缺 completed_at / 不可解析 / 区间歧义）在该端点
  会落进 `except Exception` → 500。对齐其余四端点的 409 语义。复审同时误报 http_regen
  缺该分支——实测 497-498 行已有，驳回。

### Added
- 🧪 测试从 49 扩至 52 用例（复审 P3-3 覆盖洞）：role="" 显式路径、completed_at 传 naive
  无时区 ISO（锁定按 UTC 解释）、区间倒挂病态输入。
- 📝 CHANGELOG 补 [2.5.2] 已回退说明（复审 P3-2）；README 安装示例版本同步（P3-1）。


## [2.5.4] - 2026-11-11

### Fixed
- 🚧 **流式中刷新页面的气泡定位死区**：提交提示词后 agent 流式输出中刷新网页，user 气泡
  可能既无 `original_id` 且 `created_at=0`（消息尚未持久化）——任何定位方式都无效。
  前端五按钮在 `created_at` 为 0 时直接提示"找不到消息：agent 正在流式输出，请等回复完成
  后刷新网页再试"，不发后端请求。


## [2.5.2] - 2026-11-10（已回退，未发布）

> 曾实现「同轮定位」方案（role=assistant 先定位轮次 user 消息再取该轮最后一条 assistant），
> 打包安装后经作者确认时差数据（漂移实测 8.8s 远超预期、created_at 双形态同指发送时刻），
> 判定方向不佳，整体回退至 v2.5.1，由 v2.5.3 区间定位方案取代。


## [2.5.3] - 2026-11-11

### Changed
- 🎯 **assistant 端改用区间定位（不同角色不同方法）**：user 端维持渐进窗口 ±1/2/3s 不变；
  assistant 端改用 `created_at ~ completed_at` 自适应区间——助手消息顶层 `created_at`
  （首段保存时刻）必然落在 [发送, 完成] 区间内，区间随生成时长自适应，
  彻底解决固定窗口对长漂移（实测 8.8s）失效的问题。
- 🚫 **completed_at 缺失显式报错**：assistant 定位缺少/无法解析 `completed_at` 直接抛错
  提示开发者检查官方结构（正常情况下前端按钮上下文始终携带该字段），不做静默降级。

### Added
- 📐 **右边界 +1s 容差**（`RANGE_END_TOLERANCE`）：`completed_at` 为整秒截断，
  快回复（首段保存距完成 <1s）时目标可能落进截断缝隙；左边界不放宽（同为向下截断，
  放宽可能框进上一轮助手消息）。
- 🌐 **五端点 + `_locate_message` 透传 `completed_at`**（rewind / regen / fork / delete / inspect）；
  前端五个按钮在 assistant 气泡且无 original_id（刷新前）时校验并携带 `ctx.data.completed_at`。
- 🧪 测试从 38 扩至 49 用例：区间命中（实测漂移 8.8s 复现）、Unix 秒起点、截断缝隙容差、
  role 排除、上一轮不误命中、歧义 409、缺失/空白/不可解析报错、user 端回归。


## [2.5.1] - 2026-11-10

### Changed
- ⏹️ **fork 也先停流（方案 B 补全）**：`http_fork` 入口新增 `_stop_session_stream()`。实测发现：agent 流式回复中点 fork，原会话 run 继续跑——分叉快照内容不确定（读取瞬间与定位消息可能错位），且刷新页面后 SSE 断开而后台 run 仍在跑，状态混乱。fork 的语义是「从该消息定格分叉」，与破坏性操作同样需要先停源会话

## [2.5.0] - 2026-11-10

### Added
- 🛡️ **expect_count 乐观并发校验**：`_update_content` 写入前重读磁盘，消息总数与读取时不符即抛 `SessionChangedError` 中止写入（HTTP 409），杜绝「agent 追加消息被静默覆盖导致整个上下文丢失」（自 qwenpaw-session-tools-pro 反向吸收）
- ⏹️ **主动停止流式输出（方案 B）**：WebUI 按钮触发的破坏性 HTTP 操作（rewind / regen / delete）入口处先调 `_stop_session_stream()`——经 `chat_manager.get_chat_id_by_session` 反查 chat_id，`task_tracker.request_stop` 取消运行中的 run（幂等，未运行返回 False）；**await 带 15 秒超时**防长任务取消挂起阻塞请求；反查失败/超时不阻塞操作，仍有 expect_count 校验兜底。**slash 命令不做 stop**（执行时正处于 agent run 内，stop 等于自杀）
- 🎯 **created_at 渐进窗口匹配 + role 筛选**：`find_message_by_created_at` 新增可选 `role` 参数，匹配窗口逐层放宽 ±1s → ±2s → ±3s（模块常量 `TIME_MATCH_TIERS`），每层先按 role 过滤再判定：0 条扩窗 / 1 条命中 / ≥2 条 409。前端新增 `getBubbleRole(ctx)` 判断气泡角色并随请求传递，解决「刚发消息就点 rewind 定位不到」（气泡时间戳与写盘时间漂移 1~3 秒）
- 🧹 **前端 purgeMessageCache**：破坏性操作刷新前清两类宿主本地残留——`localStorage/sessionStorage` 的 `qwenpaw_pending_user_msg_{chatId}`（宿主持久化的发送中消息，reload 后复活成气泡，即「回退后消息删不掉」的根因）+ React 内存消息 store（root fiber 遍历找 `clearSessionMessages`）。全部 best-effort；fork / regen 刷新不 purge（regen 后续还有模拟发送）

### Changed
- 🔄 **点气泡删除 = 删整轮**：`http_delete_message` 改用 `find_turn_user` / `find_turn_end`（移入 session_ops.py 便于测试）轮次感知删除（user + assistant + system 工具链，直到下一条 user），替代原版只删「相邻一对」；定位消息之前无 user 消息时退化为只删自身
- 📂 **fork 统一走 ChatManager**：`http_fork` 移除手写 `chats.json` 分支，改为 `cm.create_chat(ChatSpec(...))`，不再与运行中的 ChatManager 状态互相覆盖；源会话名改经 `cm.list_chats` 查询
- 🎯 `_locate_message` 与全部 HTTP 端点（rewind / regen / fork / delete / get_message）新增 `role` Query 参数，透传给 created_at 匹配
- 🧪 测试从 16 扩至 38 用例：渐进窗口三层、窗口闭区间边界（Δ=2.0/3.0）、role 筛选（含旧格式）、Unix 毫秒串防护、`find_turn_user`/`find_turn_end` 轮次辅助函数全集

### Fixed
- 🐛 **三端点 400/404 被吞成 500**（存量 bug，v2.4.0 起就有）：`http_rewind` / `http_fork` / `http_delete_message` 缺 `except HTTPException: raise`，`_locate_message` 抛出的 400/404 被 `except Exception` 降级为 500 且 detail 丢失——三处统一补齐（http_regen / http_get_message 原本就有）
- 🐛 Unix 时间戳解析加合理范围 `1e8 < ts < 4e9`，毫秒串误传不再产生荒谬匹配
- 🧹 清理：`session_ops.py` 死 `import json`；`_update_content` 冗余 `_detect_format` 调用；`msg_entries` 倒序遍历（无行为影响的旧残留）改正序

### Security
- 🔒 并发校验覆盖全部 HTTP 破坏性写回路径（rewind / regen / delete），写入原子性由宿主 SafeJSONSession 写入锁保证
- 🔒 stop 超时保护：`asyncio.wait_for(timeout=15)` 防 uncancelable 区域挂起阻塞 HTTP 请求

### 复审
- 🔍 3 个无上下文子 agent 并行对抗复审（后端并发安全 / 定位与轮次删除 / 前端），报 2 P1 + 12 P2；采纳修复见上（stop 超时、HTTPException 透传、测试补齐等），驳回 1 条误报（ChatSpec.created_at 实测有 default_factory 非必填），其余 P2 为存量既有行为（callApi 不查 HTTP 状态码等）保持不动

## [2.4.0] - 2026-08-14

### Added
- 🎯 **original_id 消息定位增强**：优先使用 `original_id`（UUID）精确匹配消息，不可用时回退到 `created_at` 模糊匹配
  - 前端：新增 `getOriginalId()`，从 `ctx.data.input[0].metadata.original_id`（用户气泡）或 `ctx.data.output[0].metadata.original_id`（助手气泡）提取，传给 API
  - 后端：5 个 HTTP handler 增加 `original_id` 参数，新增 `_locate_message()` 统一定位逻辑（original_id → find_message_by_id，回退 created_at → find_message_by_created_at）

### Changed
- 🧹 `find_message_by_id_or_text()` → `find_message_by_id()`：移除历史残留的文本匹配分支和 `_client_id` 匹配，只保留按 `msg.id` 精确匹配
- 🧹 删除废弃的 `getMessageId()` 前端函数（读取的 `ctx.data.message_id` / `output[0].message_id` 字段均不存在）
- 🧹 `http_get_message` 移除无效的 `message_id` Query 参数

### Removed
- 🗑 移除 `message_id_investigation.md`、`ANALYSIS.md`（message_id 方案已彻底移除，存档文档失去价值）
- 🗑 移除 `plan_original_id.md`（方案已实施完成）

## [2.3.0] - 2026-08-03

### Changed
- 🧭 **多 agent 感知**：HTTP API 的 workspace 路径从固定取 `default` 改为跟随当前 agent
  - 后端：`_get_default_workspace_dir()` → `_get_workspace_dir(request)`，用官方 `get_agent_for_request` 解析当前 agent（优先级：agent_id 参数 → request.state.agent_id → X-Agent-Id header → active agent）
  - 6 个 HTTP handler（rewind / regen / fork / delete_message / get_message / session_info）全部增加 `request: Request` 参数
  - 前端：`callApi` 用原生 fetch + `host.getSelectedAgentId()` 实时设置 `X-Agent-Id` header

### Fixed
- 🐛 **多 agent 按钮请求失败**：`callApi` 原优先走 `host.fetch`，但其内部会**再拼一次 `/api`**，与 `getApiUrl()` 返回的完整 URL 冲突 → 请求 `.../api/api/...` → 404/405。改用原生 fetch + 手动 `X-Agent-Id` 后 URL 与 X-Agent-Id 均正确
- 🐛 非 default agent（如 ChqnR9）网页按钮原先错误访问 default 的 workspace 导致 404，现在与 slash 命令一致，各自用各的 workspace

## [2.2.0] - 2026-07-20

### Changed
- 🎯 `find_message_by_created_at` 重写：统一转 Unix 秒数比较，时区修复（`timezone.utc` → `LOCAL_TZ`），先严格匹配再 ±1 秒宽松匹配
- 📡 报错机制改进：多匹配返回 `409 Conflict`，404 未找到提示"请尝试刷新网页"
- 💬 报错文案统一风格："定位消息失败，基于 created_at 寻找匹配消息，……"
- 📂 `_get_default_workspace_dir` 重写：使用 `profiles["default"].workspace_dir`，去掉兜底路径
- 🔄 regen 按钮：轮询代替 80ms 单次超时，`dispatchEvent` 代替 `.click()`

### Added
- 🧪 新增 `test_find_message.py`：16 个测试用例覆盖全部核心路径

## [2.1.0] - 2026-07-12

### Added
- 🔍 调试按钮：点击打开新标签页显示完整 `ctx.data` 探测结果
- 📄 检查按钮：用 `created_at` 匹配会话文件消息并展示完整 JSON（新标签页）
- 后端 `GET /session/{session_id}/message` 路由：支持 `message_id` 和 `created_at` 参数
- `session_ops.py`：`find_message_by_created_at()` 方法
- 🔄 regen 按钮（助手消息气泡）：rewind 到该轮用户消息位置，填入输入框并自动发送
- 后端 `POST /session/{session_id}/regen` 路由：按 created_at 定位助手消息，找到对应用户消息并 rewind
- `/noreply` slash 命令：发送消息但不触发 AI 回复，直接操作 session 文件追加用户消息
- Debug 开关：通过 `localStorage.setItem('SessionTools.debug', 'true')` 开启探查按钮 🔍📄
- 按钮排序优化：用户气泡 ⏪🍴，助手气泡 🗑🔄⏪🍴

### Fixed
- 🔍 按钮因 JSDoc 注释未闭合导致 `deepProbe` 被吞进注释，修复为 `*/` 闭合
- `created_at` 时间匹配的时区陷阱：会话文件时间是无时区本地时间（Asia/Shanghai），Unix 时间戳是 UTC，差 8 小时导致匹配失败。修复：给消息时间补 `LOCAL_TZ` 而非 `timezone.utc`，目标时间也转本地时间再比较
- ISO 格式补充 `%Y-%m-%dT%H:%M:%S.%f`（无时区带毫秒）
- 🔄 regen 按钮 React 受控组件问题：QwenPaw 输入框是 React 受控组件，直接 `inputEl.value = xxx` 不生效。使用 `nativeInputValueSetter`（`Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set`）绕过 React value 代理后生效
- 🔄 regen 按钮移除自动刷新，改为填入输入框后通过 `setTimeout` 等待 React 更新 state，再点击发送按钮，1.5s 后刷新
- 🔄 regen 按钮加确认框避免误点击
- 🔄 regen 按钮 rewind 逻辑修复：从删除助手消息改为删除该轮用户消息+助手消息（从 `messages[:file_idx]` 改为找用户消息位置 `messages[:user_idx]`）
- 🗑 删除按钮修复：用户消息连着时，检查下一条是否是助手消息，是则删一对，否则只删用户消息
- `/noreply` 修复：`created_at` 用 `datetime.now().isoformat()` 字符串替代 `datetime.now()` 对象，避免 JSON 序列化失败
- 所有按钮（⏪🍴🗑）从 `message_id` 定位改为 `created_at` 定位，统一消息定位方案

### Changed
- 前端按钮注册顺序：用户气泡只保留 ⏪🍴，助手气泡保留 🗑🔄⏪🍴
- 探查按钮 🔍📄 默认不显示，需通过 debug 开关开启
- `plugin.py` 三个路由（rewind/fork/delete）参数从 `message_id` 改为 `created_at`

### Removed
- `/continue` slash 命令（尝试后移除，无法在不依赖 ctx 的情况下实现干净的一键继续）
- 所有按钮中 `getMessageId()` 的调用（不再需要 message_id 定位）

### Known Limitations
- `output[0].metadata.original_id` 包含真实 UUID，但仅历史加载的助手消息可拿到，即时新生成的助手消息和用户消息无法获取
- `created_at` 时间匹配作为替代方案，秒级精度，适用于低并发场景
- 🔄 regen 按钮模拟 Enter 发送在部分 QwenPaw 版本中可能不生效，需手动按 Enter 发送

### 🚀 重大变更

#### 迁移到 QwenPaw 2.x 插件系统
- **移除 `min_qwenpaw_version`** → 改用 `qwenpaw_version: {min: "2.0.0", max: "2.1.0"}`
- **移除 AgentRunner monkey-patch** → 新版 QwenPaw 使用 `Runtime` 替代 `AgentRunner`
- **控制命令改用新版 `ControlContext`** → `RewindCommandHandler` / `ForkCommandHandler` 使用新版 `BaseControlCommandHandler` 模式
- **`/regen` 改用 `register_slash_command()`** → 修改 `ctx.input_msgs` 后返回 `None`，让 agent 继续处理

#### 🐛 修复：虚拟滚动导致回退不准
- **根因**：旧版通过 `MutationObserver` + `querySelectorAll` 获取 DOM 气泡索引，QwenPaw 的虚拟滚动导致 DOM 只渲染可见消息，索引与文件索引无法对应
- **修复**：前端改用 `window.QwenPaw.chat.requestActions.add()` 和 `chat.actions.add()` 注册按钮，通过 React state 驱动，`onClick` 回调中拿到消息 ID（`data.id`），彻底绕过 DOM 索引

#### 消息 ID 定位替代 DOM 索引
- **HTTP API 参数**：`to_message_index` → `message_id`
- **后端新增**：`SessionOperator.find_message_by_id()` 按消息 ID 精准定位
- **移除**：`_dom_to_file_index()` 函数

### ✨ 功能改进

#### 会话文件格式兼容
- **自动检测新旧格式**：`_detect_format()` 识别 `state["agent"]["memory"]["content"]`（旧）和 `state["agent"]["state"]["context"]`（新）
- **保持原格式写回**：`_update_content()` 和 `fork()` 自动检测格式，保持原样保存
- **消息提取兼容**：`trim_last_round()` 和 `_get_role()` 支持新旧两种消息结构

#### ChatManager 访问更新
- 改用新版 `workspace.chat_manager` 属性（ServiceManager 模式）
- 分叉会话自动注册到 ChatManager，WebUI 侧边栏可见

---

## [1.2.0] - 2026-06-02

### 🐛 Bug 修复

#### 回退功能 (Bug1)
- **问题**：回退操作漏掉了目标会话（只删除了助手回复，保留了用户消息）
- **修复**：回退现在会删除整个目标消息及之后的所有内容
- **新增**：回退后，如果输入框为空，会自动填入被回退的用户消息文本

#### 助手消息按钮 (Bug2)
- **问题**：助手消息气泡没有显示操作按钮
- **修复**：基于实际 DOM 结构（`.qwenpaw-bubble-footer-left/right`）精准注入按钮
- **优化**：用户消息按钮在右侧，助手消息按钮在左侧

### ✨ 功能改进

#### 删除按钮
- **修改前**：删除整轮对话（用户消息 + 所有助手回复）
- **修改后**：
  - 用户消息：只删除该条用户消息
  - 助手消息：删除整个回复链（包含所有工具调用和最终回复）

#### 分叉按钮
- **修改前**：只能从用户消息位置分叉
- **修改后**：任意位置都可以分叉
  - 用户消息：保留到该用户消息（含）
  - 助手消息：保留到整个回复链结束

#### 回退按钮
- **修改前**：所有消息都显示回退按钮
- **修改后**：只在用户消息显示回退按钮

### 🔧 技术改进

#### 助手回复链处理
- 识别并正确处理一次助手回复包含多条记录的情况：
  ```
  assistant[tool_use] → system[tool_result] → ... → assistant[text]
  ```
- 删除/分叉操作会识别整个回复链的边界（以用户消息为界）

#### DOM 选择器优化
- 使用精确选择器替代模糊匹配：
  - 消息容器：`.qwenpaw-bubble[data-role]`
  - Footer 容器：`.qwenpaw-bubble-footer`
  - 用户按钮区：`.qwenpaw-bubble-footer-right`
  - 助手按钮区：`.qwenpaw-bubble-footer-left`
  - 输入框：`.qwenpaw-sender-content`

### 📝 文档更新
- 更新 README.md，添加 WebUI 按钮功能说明
- 添加详细的架构说明和工作原理
- 添加 DOM 选择器说明

---

## [1.1.0] - 2026-05-30

### 🐛 Bug 修复
- 修复 fork API 参数名错误（`at_message_index` → `to_message_index`）
- 使用 `get_or_create_chat` 替代 `create_chat` 注册分叉会话
- 增强 `_try_get_chat_manager` 的 fallback 机制

### ✨ 功能改进
- 新增 HTTP API 端点（rewind/fork/delete/info）
- WebUI 注入操作按钮（⏪🍴🗑）
- 不修改核心代码，纯插件式扩展

---

## [1.0.0] - 2026-05-28

### 🎉 初始版本
- 支持 `/rewind [N]` 命令回退 N 轮对话
- 支持 `/fork [N]` 命令分叉新会话
- 支持 `/regen` 命令重新生成回复
- 会话文件自动备份
- 多 agent 工作区隔离
