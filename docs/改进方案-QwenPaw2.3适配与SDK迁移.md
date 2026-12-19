# 改进方案：QwenPaw 2.3 适配与 SDK 迁移

> 状态：**实施中**（P0/P1 已完成，P2/P3 进行中，详见下方「实施进度」）。三路子 agent 源码探查 + 主会话前端接口复核，基线为
> QwenPaw tag `v2.3.1`（`48ed7eb7`，2026-12-15；本机安装版本），工作树 HEAD
> `287dde13`（2026-12-16）仅作对照。插件基线 v2.6.5。
> 经三路子 agent 交叉复审 + 主会话逐条抽验（2026-12-17）：核心证据链成立，
> 已修正复审发现的行号/数字/致命漏洞；文中"实测数据"来自 2026-12-17 本机
> 运行态会话库（internal-debug-tools 只读），非静态源码。
>
> 下方技术分析是实施前的调研记录，保留供回溯；各阶段当前状态以「实施进度」块与章节标注为准。

> ## 📌 实施进度（2026-12-18）
>
> | 阶段 | 状态 | 版本 | 关键内容 |
> |------|------|------|----------|
> | **P0** · regen 走原生契约 | ✅ 已完成 | v2.7.0 → v2.7.2 | 改走宿主原生 `qwenpaw_regenerate_from` 回退、新会话按 client id 定位 + 附件回灌；v2.7.2 修助手气泡 regen 空 content → `MODEL_EXECUTION_ERROR` |
> | **P1** · fork 全面下线 | ✅ 已完成 | v2.8.0 | 删除插件 `/fork` slash、两处 🍴 按钮、`http_fork` 端点、`SessionOperator.fork()` 及 history.db 复制/seq 重映射；改用 QwenPaw 原生 Turn fork |
> | **P2** · rewind/delete 改库 | 🔄 进行中 | — | 主会话实施中 |
> | **P3** · SDK 1.0.0 迁移 | 🔄 进行中 | — | 主会话实施中 |

## 一、背景与分水岭

commit `903d64b1`（2026-11-27，`feat(chat): add append-only session storage, paginated history and native Turn forks`）是分水岭，一次改造带来三件事：

- 展示历史权威源从 `sessions/*.json` 全量快照换成 append-only transcript（`transcripts/<storage_id>.db`，映射在 `transcript_catalog.db`）；
- 历史改为按 turn 分页 + 虚拟窗口，用户能看到很久以前的消息；
- 引入原生 **Turn fork** 与 turn 级历史改写契约。

插件 v2.6.5 于 2026-11-29 发布，恰好跨过该提交但未适配，仍停留在「改 `sessions/*.json` + 全局 `history.db` + 前端 reload」的旧模型。

## 二、三个现象的确定根因

### regen 后旧消息从模型上下文消失、UI 仍显示

- 插件 rewind 只截断 `sessions/*.json` 的 `agent.state.context`（`plugin.py:461-523` → `session_ops.py:1189-1226`，`SafeJSONSession` 在 `session_ops.py:418-425`），**没有 transcript 写路径**。
- 展示历史来自另一条链路：`GET /api/chats/{id}?full_history=1`（`app/chats/api.py:2291-2369`，默认 `full_history=True`）→ `_read_history_page`（`:133-189`）→ `TranscriptHistoryStore.get_page`（`history_store.py:160-181`）→ `TranscriptStore.get_page`（`transcript.py:2594-2820`），全量翻页后由 `sessionApi/index.ts:2402-2469` 转气泡。
- 复现链路：插件删 JSON context（模型上下文干净 ✅）→ transcript 旧 turn 行仍在 → reload 后从 transcript 全量读回 → 旧气泡重建。
- 旧轮隐藏需要两个条件同时成立：`_VISIBLE_TURN_AT_SNAPSHOT`（`transcript.py:51-56`）要求存在带 `turn.completed` 事件的 replacement turn；`transcript.py:2511-2522` 要求新 turn 带 `replaces_turn_id` 且 completed 才给旧消息打 `superseded_at`。插件重发包两者都没有 → 旧轮永久可见。
- 逐源排除（已确认，非根因）：`history.db` 的 `conversation_history`（前端不读，只在 legacy 迁移/召回时介入，`app/chats/session.py:678-688`）；React/SDK 内存 store（reload 即清空）；localStorage `qwenpaw_pending_user_msg_*`（v2.3.1 生产代码零写入，且 regen 路径 `refreshPage(sessionId, false)` 本就跳过 purge）。SSE 回放仅用于重连在跑的 turn，与浏览旧历史无关。

### 官方 fork 与插件 fork 并存

- 官方有三套 fork，WebUI 里看到的是原生 Turn fork（`903d64b1` 引入，v2.3.1 首发）：`TurnForkAction.tsx`，后端 `POST /api/chats/{id}/fork`（`app/chats/api.py:1455-1672`），body 仅 `turn_id`。另有子 agent fork（`POST /api/fork/agent`，`app/routers/fork.py`，2026-07-10 引入）和 coding-mode `fork_project`，不与插件直接冲突。
- 「官方 fork 不碰 history.db」在 v2.0.0～v2.3.0 成立，**v2.3.1 已失效**：官方经 transcript 事件重放复制历史到每会话库（`transcript.py:1670-1845`、`1567-1668`，`projection_rebuild.py:336-379`）。
- 双按钮：官方 `GitFork` 与插件 `🍴` 会同时出现在已完成的助手气泡上，两侧注册表独立、无语义去重（`index.tsx:6086-6103` 官方 fork action 段，`...pluginActions` 追加点在 `:6104`、定义在 `:5341`，v2.3.1 行号）。
- 致命点：v2.3.1 新建会话不再有 `sessions/*.json`（`DatabaseSession` 为准，`app/workspace/workspace.py:961-976`），插件 `SafeJSONSession.get_session_state_dict(..., allow_not_exist=False)` 抛 `AgentStateError` → 插件 fork/rewind/regen 在新会话上不可用。
- 机制冲突：插件 fork 复制全局 `history.db` 行并按 `dedup_key` 重映射 seq；官方保留原 seq 并重放到每会话库。两者不能叠加，否则 `index`/`model_turn_seq`/`leaf_by_id` 指向错行。

### 历史清除困难

- 没有官方逐条删除 turn/message 的 HTTP API：`app/chats/api.py` 只有 `GET /messages`（`:2113`）、`GET /user-messages`（`:2196`）、`DELETE /chats/{id}`（`:2504`）、`batch-delete`（`:1745`）等整会话级写操作。
- 官方 regen 语义是**逻辑遮蔽**不是物理删除（见上）。`/clear` 只重置模型运行时上下文（`runtime/backends/execution.py:714-724`），不删展示历史。
- 双库 + 迁移标记：`sessions/*.json` 只是 legacy 迁移输入；迁移完成标记 `migration:completed:{session_id}`（`app/chats/session.py:1074-1098`）存在时改 JSON 不会重新导入；反向若删 transcript 而 JSON 在、标记不在，会经 `get_legacy_snapshot` + `legacy_reconstruction.py:105-140` 把历史重新灌回。
- 残留面还包括 `context_revisions`/`revision_components`/`content_objects`、`agent-delta-v1`、`history.db` 的 FTS、备份快照与 `dialog/*.jsonl` offloader。

## 三、官方 turn 契约相比「直接改 JSON」的优势

局限与代价在末节一并列出，避免只讲好处。

- **上下文与展示历史一致**：`prepare_console_regeneration`（`runtime/console_turn_state.py:89-122`）在 SESSION_LOAD 阶段截断 `state["context"]` 并整块 `data.pop("scroll")` 让 scroll 簿记从 context 重建；同一标记驱动 `transcript_recorder.py:313-336` 写 `replaces_turn_id`。一次请求同时改两处，消除插件「上下文清了 UI 没清」的不一致。
- **原子性与回滚**：fork 在 `app/chats/api.py:1547-1626` 内完成 turn 截断复制、runtime state 复制、recall 事件重放与 `rebuild_projections()`，失败时删除新建会话回滚（`:1647-1653`）。插件的多步文件写 + SQL 直插无等价事务。
- **可见性靠事件判定，不靠物理删除**：旧轮是否被隐藏取决于「存在 replacement turn 且 `turn.completed` 事件已提交」（`transcript.py:51-56`），因此流式生成中途刷新不会把旧轮误删；生成失败/取消时旧轮保留。这是刻意设计的失败安全。
- **幂等与可定位**：`find_turn_for_message()`（`transcript.py:3018`、`transcript_catalog.py:1513`）统一把 `message_id` / `client_message_id` 解析成 `turn_id`；`qwenpaw_client_message_id`（`utils/clientMessageId.ts`）驱动 turn 记账（`transcript_recorder.py:_resolve_turn_id → f"client:{client_id}"`）。
- **跨会话谱系**：官方 fork 产物带 `parent_chat_id`/`fork_turn_id`/`fork_turn_seq`（`api.py:1537-1539,1565`），由 `ForkBoundary.tsx` 显示来源；插件 fork 这三项为空。
- **审计与可回溯**：append-only `event_log` + revision 链（`context_revisions`、`revision_components`、`content_objects`）保留每次改写的前后状态，支持历史快照与 fork 重放。
- **并发边界校验**：`fork-capability`（`api.py:1366-1397`）要求 turn 已 completed/cancelled 且有 committed revision、前缀无 running turn，避免在生成中途产生不确定快照。

**局限/代价**：无逐条删除 API；capability 边界会拒绝插件原来的「任意消息 / N 轮前分叉」；生成失败/取消时旧轮不遮蔽；revision/delta 与 FTS 仍会残留，需 `legacy_cleanup.cleanup_database(apply=True)` 才真正回收（定义在 `legacy_cleanup.py:234-281`，`:153` 是辅助函数 `_retire`）；schema 十余张表带 FK/CASCADE 与 `application_id` 校验（`transcript_schema.py:182-192`），手工改库易让 `TranscriptStore` 拒绝打开。

结论：涉及「改已提交轮次的历史」的场景应走 turn 契约；legacy JSON 操作仅对未迁移的老会话可接受，且必须标注为 legacy 分支。

## 四、官方前端是否有「改气泡 / 刷新」的插件接口（结论：没有）

- `window.QwenPaw.host`（`console/src/plugins/hostExternals.ts:56-75`）暴露的是 React/ReactDOM/antd、`getApiUrl`、`getApiToken`、`prepareBrowserSession`、`getSelectedAgentId`、`getCurrentSessionId`、`fetch` 等**读取与请求类**能力，没有删/改气泡、清消息、刷新会话或失效历史缓存的方法。
- 插件可注册的 Chat 扩展位（`console/src/plugins/registry/slotKeys.ts:23-58`）共 **14 个 scalar + 14 个 list**（复审更正，原写 13+13）：scalar 全是欢迎语/标题/占位符/主题色，list 是 `actions`、`requestActions`、`cards`、`customToolRender`、`codeBlocks`、`requestPayloadTransforms`、`responsePrepend/Append` 等**UI 注入位**，不含消息操作或刷新。
- **装在的生产 bundle 里能挖到内部实现，但不能直接调用**：`chat-vendor-laW7lk-Y.js` 中 `removeMessageById` 是 `useChatMessages` hook 返回的闭包（`y=useCallback(function(x,S){flushSync(function(){f({id:x},S)})},[f])`，与 `createResponseMessage/updateMessage/getSessionMessages` 同组），`setSessionMessages`/`clearSessionMessages`/`getSessionMessages` 是 SDK 顶层 context 默认值对象 `$w` 的方法（`qn($w)` 建 Context，`pos≈190451`）。它们是 minified 后的局部变量，未挂到 `window.QwenPaw` 或任何全局对象。
- 唯一可触及路径是插件现用的 React fiber 遍历（`frontend/index.js:170-199`）：从 root fiber 找 `memoizedProps.value` 里带 `clearSessionMessages`/`setMessages` 的 Context value 取方法。`removeMessageById` 不在该 Context 上，需另找 hook 的 fiber 链（更脆弱，且 `setSessionMessages` 本身已被确认是宿主内部 store 方法）。即使挖到也是**未公开内部实现**，函数名与 store 结构随每次前端构建变化，QwenPaw 升级即失效——与 purgeMessageCache 同样的 best-effort 性质，且这次目标在生产代码已零引用。
- 因此插件仍只能「HTTP API 改状态 + `window.location.reload()`」。React 内存残留与 pending 气泡只能靠刷新前的 `purgeMessageCache` 兜底，而该函数的两个清理目标在 v2.3.1 生产代码已零引用，属于遗留防御。

## 五、待办方案

### P0 · regen 走原生契约（三路复审后修正，见下方警示）

> ✅ **已实施 v2.7.0 / v2.7.2**：v2.7.0 改走宿主原生 `qwenpaw_regenerate_from` 契约（新会话按 client id 定位 + 附件回灌）；v2.7.2 修复助手气泡 regen 空 content 触发 `MODEL_EXECUTION_ERROR`（按 client id 从 transcript 反查 content blocks）。下方技术分析保留为实施前调研记录。

> ⚠️ **复审致命项（已抽验属实）**：原"最小修复=只加返回字段+前端字段"的方案在 v2.3.1 **新会话上完全不可行**，不能按旧表述实施：
> - **新会话走不到返回那一步**：`http_regen` 返回前先 `op.get_messages()`（plugin.py:493）+ `op._update_content()`（:513），均经 `SafeJSONSession.get_session_state_dict(..., allow_not_exist=False)`（session_ops.py:465-470/1206-1211），新会话无 `sessions/*.json` → 抛 `AgentStateError`。**必须为新会话走 transcript 公开 API 定位、并删掉插件自己的 context 回退**（交给宿主 SESSION_LOAD 的 in-memory rewind）。
> - **"退用消息 id"形态错误**：`prepare_console_regeneration`（console_turn_state.py:104-116）中，target 是字符串**只比** `message.metadata[CLIENT_ID]`，是 dict **只取** `target.get("message_id")` 比 `message.id`——**不认 `{"client_message_id":...}`**（那是 recorder/find_turn 的形态）。契约写死：client id 用**裸字符串**，message id 用 `{"message_id": <id>}`，禁用 client_message_id dict；否则必抛 `ValueError`。本机多数 legacy 会话首条 user 无 client id，fallback 是常态不是边缘。
> - **P0 只覆盖最后一轮 regen**：prepare 只认最后一个 user turn，插件任意旧气泡 regen 无官方等价物；旧气泡按钮需灰掉或走 P2 自研路径。


**实施实测：`qwenpaw_client_message_id` 双端成对可见（v2.7.0 方案的核心前提，已确认）**

v2.7.0 的新会话方案依赖"前端气泡能拿到 client id，且它就是宿主 prepare 在 context 里匹配的那个值"。用 internal-debug-tools 连宿主进程 + 源码核对，确凿证据：

- 前端气泡 data 来源：`convertMessages`（sessionApi/index.ts:590）→ `buildUserCard` 把 transcript `msg.metadata` **原样透传**到 `input[0].metadata`（`metadata: msg.metadata ?? null`）。插件 `getRegenClientId` 取 `input[0].metadata.qwenpaw_client_message_id` 拿到的就是它。
- 宿主匹配源：`prepare_console_regeneration`（console_turn_state.py:104-116）字符串分支拿 target 比 `context` 里 user 消息的 `metadata[CLIENT_ID]`（`CLIENT_ID="qwenpaw_client_message_id"`，实测值）。
- **两边是否同一个值**：同一会话实测——context 里带 client id 的 user 消息有 16 条，transcript user 消息带 client id 的有 17 条，**交集 16、context-only = 0**，即 context 里的 client id 全部能在 transcript 找到且相等。逐条抽样：`transcript.msg.metadata.qwenpaw_client_message_id == context.user.metadata.qwenpaw_client_message_id` 成立。
- 端到端：`prepare` 的字符串分支用最后一条 user 的 client id，实测精确匹配到该 turn（index 38，match=True）。
- **两类气泡都有可靠 client id（作者实测发现，回复完成后即时可见）**：
  - 用户气泡：`input[0].metadata.qwenpaw_client_message_id`；
  - 助手气泡：自身无 `qwenpaw_client_message_id`，但 `output[0].metadata.qwenpaw_transcript_position.turn_id = "client:<本轮 user client id>"`——去掉 `client:` 前缀即得。实测 assistant/tool 消息都带此字段，且该值 == context 最后一条 user 的 client id == prepare 匹配值（MATCH=True）。`getRegenClientId` 已据此实现两类气泡，不再依赖 catalog 兜底。
- **边界**：① 个别 steering 消息 metadata 为空但不进 context user 列表，不影响；② transcript 的 `message_id`（`msg_` 前缀体系）与 context 的 message id（32 位 hex，即前端 `original_id`）**是两套不同 id**——这是不能用 message_id 定位、必须用 client id 的根本原因。
- 浏览器直连验证前端渲染态时被 SDK `PROTECTED_TAB_REQUIRES_EXPLICIT_OVERRIDE` 拦住（不绕过保护），故前端侧结论基于源码透传链路 + 真实库数据，非浏览器实测。
- 后端 `plugin.py` 的 `/regen`：新会话分支用 transcript 公开 API（catalog `find_turn_for_message` / `GET /api/chats/{id}?full_history=1`）定位 user 消息与其 `qwenpaw_client_message_id`（由前端 `clientMessageId.ts:27-42` 写入，非 `console_turn_state.py:77-85`；后者是 `stamp_console_turn` 读 id）；返回 `regenerate_from`（裸字符串 client id，或 `{"message_id": id}`）。legacy 分支保留旧路径但同样须避免在宿主回退前删掉目标消息。
- 前端 `frontend/index.js` 裸 POST 的 `sendBody` 增加顶层 `request_context: { qwenpaw_regenerate_from: result.regenerate_from }`。
- 配套加固（均已抽验）：`channel` 用 `resolve_identity` 解析结果并**断言 == "console"**（`/console/chat` 固定 console channel，不强写）；停流 `_stop_session_stream` 传真实 `user_id`（宿主 `get_chat_id_by_session(session_id, channel, user_id=None)`，manager.py:948-963）；`client_message_id` fallback 对齐宿主 `createClientMessageId()`（优先 `crypto.randomUUID`）。**不**改 `refreshPage(false→true)`——regen 仍起新 run，purge 目标已零引用，改 true 无收益且有干扰流式渲染风险。
- 边界验收：新回复 failed/cancelled 时无 `turn.completed`，旧轮不遮蔽（保留旧内容），需 UI 文案说明。

### P1 · fork 废弃插件实现，全面改用官方（作者已拍板）

> ✅ **已实施 v2.8.0**：插件 fork 全面下线并删除。实际删除——WebUI 两处 🍴 按钮注册（`makeForkButton` + `requestActions`/`actions` 挂载）、`/fork` slash（`_handle_fork_slash`）、`http_fork` HTTP 端点、`SessionOperator.fork()` 及其三步修复（history.db 行复制 `_copy_history_rows` + scroll seq 重映射 `_remap_scroll_index` + 清持久化判定位）、`plugin.json` description 与 README 的 fork 文案、约 170 行 fork 测试；分叉改用 QwenPaw 原生 Turn fork 按钮。下方技术分析保留为实施前调研记录。

- 决定：**不再保留插件 fork 实现**，整体下线清单（复审补全）：WebUI **两处** `🍴` 按钮注册点（用户气泡 `requestActions` index.js:873 + 助手气泡 `actions` :882）、`/fork` slash（plugin.py:302 `_handle_fork_slash`）、`http_fork` 端点、`SessionOperator.fork()` 及三步修复（session_ops.py:284-324 专用 helper + 清 7 键 + 复制全局 history.db + seq 重映射）、`test_find_message.py` 约 170 行 fork 测试（:950-1119）、README.md 的 `/fork` 文案（:7/27/35/43-44/127/162）、plugin.json description 的 `/fork`。
- 理由：v2.3.1 新会话已无 legacy JSON，插件 fork 路径在那里必然抛 `AgentStateError`；官方 fork 经 transcript 事件重放复制历史、带谱系字段、有原子回滚与 capability 边界校验。两套并存还会造成双按钮 + 双 stop/双注册。
- 官方入口：`GET /chats/{chat_id}/fork-capability?turn_id=...`（`api.py:1366-1397`）→ `POST /chats/{chat_id}/fork` body `{"turn_id": ...}`（`api.py:1455-1672`），前端 `TurnForkAction.tsx` 已内置，插件不再注册任何 fork 按钮。
- 影响（复审修正，比旧稿保守）：legacy 老会话**未必**都能用官方 fork——`can_fork_turn`（steer_store.py:224-260）要求 turn completed/cancelled + `turn_context_revision` 有行 + 前缀无 running；实测本机 683 个 legacy turn 中 160 个缺 `turn_context_revision`（39 个会话受影响）。落地时须先查 fork-capability，false 时禁用按钮/提示，不能假定所有 legacy 会话可分叉。`/fork [N]` 语义不再提供（作者接受的取舍）。
- 文档/记忆：v2.5.6 的 fork 三步修复标记为**已废弃**。验收不变量相应改为"保留的 rewind/regen/delete/find 断言不得回退"（fork 测试随 P1 删除/改写，不再要求"test_find_message.py 既有断言不得回退"）。

### P2 · 历史清除能力（方案未实施，含只读实测记录；实施前置实验未完成）

- 官方无逐条删除能力；如确需「彻底清某段历史」，源码级需同时处理 `transcripts/<storage_id>.db` 多表、`transcript_catalog.db` 映射、`history.db` + FTS、`sessions/*.json`（防无迁移标记时重新导入）、`dialog/*.jsonl` 与备份快照。
- 直接改库风险：FK/CASCADE 与 `validate_database`（`transcript_schema.py:182-192`）拒绝残缺 schema；WAL/SHM + catalog handle 未释放会继续写回（`transcript_catalog.py:1602-1609`）；FTS 不同步触发 integrity-check rebuild。
- 优先级低于 P0/P1，且需要用户先明确「清除」的准确语义（遮蔽即可，还是物理擦除）。

**实测计划（作者要求：拿测试会话验证改库能否让 UI 旧气泡消失；本方案只写步骤，不执行）**

- 样本：使用独立的 `transcripts/<storage_id>.db` 副本，不动当前会话库。现有小库可做样本（当前用户 workspace 的 `transcripts/` 下多个 2~7MB 的 `*.db`），当前会话库与目录内其它库不参与。
- 步骤一（停写入）：确认目标会话无在跑的 run；复制 `transcripts/<storage_id>.db` + `-wal`/`-shm` 到独立目录；`transcript_catalog.db` 也复制副本，避免 catalog handle 继续写回。
- 步骤二（改库候选）：① ~~只打 `superseded_at`/`replaces_turn_id`~~ **已否定**（不满足可见性过滤，见 113/169）；② 按 turn 物理删行**为主路径**，但见下方致命警示——必须**同时**处理 `event_log` 事实级闭集，否则 `rebuild_projections()` 会从 event_log 全量重放把删掉的 turn 复活。改前用 `validate_database`（仅 schema 校验，不等于语义正确）校验，改后用 `get_page` 结果 + FTS integrity-check + fork/recall 冒烟验收。
- 步骤三（UI 验证）：**采用"直接写回原库"路径（作者拍板，不走 export/restore 快照）**。核心安全机制已实测：`TranscriptStore._transaction()`（`transcript.py:153-164`）是 `with self._lock`（`threading.RLock`）+ `BEGIN IMMEDIATE` + commit/rollback，官方所有写（`commit_turn` 等）都走它。**整段改库必须用 `with store._transaction():` 而非裸 `with store._lock:` + `execute`**——后者依赖隐式事务、不显式 commit 会挂住写锁（复审致命项，已抽验）。这是"宿主会不定期打开"问题的答案：**用同一实例的锁+事务排队**。
  - 操作：通过 `ws.transcript_store` → `_lease(session_id=,user_id=,channel=,create=False)`（私有面，**必须传 create 关键字**，否则 TypeError；`_lease` 会 `active+=1` 阻止宿主回收并走 `_condition` 处理迁移重置，不能照抄调试用的 `catalog._handles[storage_id]` 直取）→ `store = handle.store`（官方连接，非自己 `sqlite3.connect`）→ **一个** `with store._transaction():` 内完成：删 turn 多表 + 中和 event_log + 投影层清理（嵌套调用安全，`in_transaction` 时直接 yield）。
  - 前置：进入前在 `_condition` 下确认 `handle.running_turns` 为空且库里无 `status='running'` turn（实测当前会话有过 turn 19 在 running；`store._lock` 只串行化事务、不覆盖"流式中但不在事务里"的窗口）；`PRAGMA foreign_keys=ON` 保证级联删除生效。
  - ⚠️ **event_log 致命项（已抽验）**：`rebuild_projections()`（`projection_rebuild.py:249-306`）先 `DELETE transcript_turns/messages`，再从 `event_log ORDER BY seq` 全量重放（`:42`）重建——**只删表却留 event_log，再调 rebuild 等于删了又复活**。物理删 turn 必须同时删/中和对应 event_log 事实行（或追加 `turn.excluded` 事件 `:231-236`），“先删事实、再 rebuild”是强制顺序。`session_runtime`/`context_revisions`/`turn_context_revision` 同样会从 `runtime.committed` 等事件重建，需按**事实级闭集**处理，不是表级清单。
  - `next_turn_seq`：文档旧稿"不回退留空洞"与 rebuild 冲突——`rebuild_projections()` 会置 `next_turn_seq=1` 再按 `MAX(turn_seq)+1` 重算（`:261-265,297-306`），调 rebuild 即回退。二选一明确，不可并存。
  - 被否决的路径：① 直接覆盖 `transcripts/<storage_id>.db` 文件——`_store_path` 硬编码路径且 `_lease` 持有活连接，覆盖会与活句柄写交错（实测句柄在两次调试调用间就被宿主关掉重建过）；② export/restore 快照——作者认为过于复杂，不选。
  - 验证动作：写回后刷新前端 `GET /api/chats/{id}?full_history=1`，观察旧气泡是否消失；记录 `transcript.py:2511-2522` 的 `superseded_at` 与 `turn.completed` 事件是否齐全。
- 步骤四（结论落库）：实测结论已写回本文 P2——打标记不可行、删行可行但必须中和 event_log 事实闭集；**实施前置的"删事实 vs rebuild"端到端副本实验尚未做，做完才定实现形态**。
- 硬约束：全程用副本；不动当前会话库；改库前停 agent/释放 handle；FTS 不同步会触发 integrity-check rebuild；`sessions/*.json` 无迁移标记时会被重新灌回。

**"遮蔽能不能直接删行？"—— 实测结论：UI 层面可行，且比造 replacement turn 简单**

实测（internal-debug-tools，只读查 schema + get_page 源码）：

- `get_page`（`transcript.py:2594-2820`）以 `transcript_turns` 为**驱动表**：`SELECT t.turn_seq FROM transcript_turns t WHERE ... EXISTS (SELECT 1 FROM transcript_messages ...) AND _VISIBLE_TURN_AT_SNAPSHOT ...`，再 `FROM transcript_turns t CROSS JOIN transcript_messages m WHERE t.turn_seq IN (...)`。→ **turn 行删掉后不会再被列出**，无需造带 `turn.completed` 事件的 replacement turn。这是对前面"只打 superseded_at 不行"的更正：打标记走可见性过滤行不通，但**直接删 turn 行走的是"不存在即不列出"，可行**。
- 级联关系（实测 CREATE TABLE 原文）：
  - `transcript_messages` 有 `FOREIGN KEY(session_id, turn_id) REFERENCES transcript_turns(session_id, turn_id) ON DELETE CASCADE` → 删 turn 自动删消息；
  - `transcript_blocks` 有 `FOREIGN KEY(session_id, message_id) REFERENCES transcript_messages(session_id, message_id) ON DELETE CASCADE` → 连带删块；
  - `event_log` **无外键**（独立 append-only 日志），`conversation_history` **无外键**（独立投影表）——这两张不会自动清。
- 需要一并处理的残留（否则会"UI 没了但别处还在"）：
  1. `event_log`：**必须删/中和对应事实行**（不能"留着"——虽不参与 get_page，但 `rebuild_projections()` 会从它全量重放把删掉的 turn 复活，见步骤三致命警示）；
  2. `conversation_history` + FTS：scroll/recall 投影层（不同会话库实测 159~170 行），需 `rebuild_projections()` 或按 seq 删并同步 FTS；
  3. `context_revisions`（实测 14 条 `turn_commit`）+ `revision_components`/`content_objects`：历史状态链；
  4. `transcript_sessions.next_turn_seq`（实测 16）：**注意** `rebuild_projections()` 会置 1 再按 `MAX(turn_seq)+1` 重算（projection_rebuild.py:261-265,297-306）——调 rebuild 即回退，"留空洞不回退"只在**不调 rebuild 而手工删**时成立，两者不可并存；
  5. `session_runtime`（1 行）的 context 是否还引用被删 turn 的消息 id——若 rewind 语义需同步回退 context，这里也要改。
- 推荐操作顺序（事实级单事务，非表级）：`with store._transaction():` 内先删/中和 event_log 事实（否则 rebuild 复活）→ `DELETE transcript_turns WHERE turn_seq>=?`（级联删 messages/blocks）→ 处理 conversation_history+FTS、context_revisions/runtime 事实闭集 → 提交 → `GET /api/chats/{id}?full_history=1` 验证旧气泡消失 + FTS integrity-check + fork/recall 冒烟。
- 未实测项：删行后 `next_turn_seq` 变化对分页游标、fork 边界、recall 的影响；"删事实 vs rebuild"端到端实验未做（实施前置）；改库期间宿主若有活跃 handle 会写回（实测句柄在两次调用间就被宿主关闭/重建过一次，印证 lease 风险）。
- 说明：以上"实测数字"来自不同会话库/不同时间快照，数字不一致属正常，不代表矛盾。

**"是不是 SQLite？官方怎么打开？能否共享读写？"—— 实测结论**

- **是标准 SQLite 3**，用 Python 标准库 `sqlite3` 直开文件；无外部 DB 服务。
- **官方打开方式**（源码 + 实测 PRAGMA）：
  - `TranscriptStore.__init__`（`transcript.py:103-109`）：`sqlite3.connect(sqlite_uri(path,"rwc"), uri=True, check_same_thread=False)`，长连接持有；PRAGMA `journal_mode=WAL`、`foreign_keys=ON`、`busy_timeout=5000ms`，`row_factory=sqlite3.Row`。
  - 读路径 `_read_connection()`（`transcript.py:131-145`）：每次**新开短连接** `mode=ro` + `PRAGMA query_only=ON`，用完关闭。
  - `sqlite_uri()`（`src/qwenpaw/utils/sqlite_uri.py`）只是把绝对路径（含 Windows `C:/...`、UNC）编码成 `file:///...?mode=ro|rw|rwc` 的 URI，去 `\\?\` 前缀，无特殊加密。
  - **两套不同的库**：`transcript_catalog.db`（catalog 长连接，`journal_mode=delete`，表 `transcript_files/deletion_operations/pending_forks`）与 `transcripts/<storage_id>.db`（每会话一库，`journal_mode=wal`，表 `transcript_turns/messages/blocks/event_log/...`）。实测 catalog 里没有 `transcript_turns`。
- **共享读：可以**。实测用独立 `sqlite3.connect(sqlite_uri(path,"ro"), uri=True)` 打开同一个会话库，成功读到 16 个 turn；`ro` 连接写被 SQLite 拒绝（`attempt to write a readonly database`）。WAL 模式下多读连接并发安全。
- **共享写：SQLite 层面可以，且数据安全；风险在应用层语义，不在 WAL**。实测同库 `journal_mode=wal`、`synchronous=2`(FULL)、`busy_timeout=5000`、`wal_autocheckpoint=1000`，SQLite 3.51.2；官方 `commit_turn` 用 `with self._transaction()` 事务包裹。→ **WAL + FULL 的写是 crash-safe、事务原子的，独立连接同步写不会损坏库文件**——这一点已实测确认。独立 `mode=rw` 连接也实测能打开同库。
- 风险在两个不同层面，不要混：
  - **存储层（数据安全）**：WAL 保证事务原子与崩溃恢复，多连接写在 `busy_timeout` 内串行化，`synchronous=FULL` 确保落盘。这层**没问题**。
  - **应用层（语义正确）**：① 官方 catalog 用 `_handles[storage_id]` 缓存活 `_SessionHandle` 并做 `recording_lease`（`transcript_catalog.py:460`）记账，独立写入不更新这些簿记 → 租约/运行态不一致；② 实测两次调试调用之间官方把 handle 关掉又重建了一次，说明宿主会自行回收/重开连接，独立写需处理锁竞争（`busy_timeout` 会等，但业务上可能读到中间态）；③ 级联删除依赖 `PRAGMA foreign_keys=ON`，独立连接默认关闭，必须手动打开；④ 投影层（`conversation_history`+FTS）与 revision 链不会因删 turn 自动更新。
  - → **共享读安全；共享写的"库文件安全"由 WAL 保证，但"业务语义正确"需自己承担 lease/投影/租约一致性**。因此实测计划坚持用副本，不是怕写坏库，而是怕写出一个宿主逻辑不认的状态。

**官方句柄能否直接拿来用？—— 能，且是公开路径，但公开面不含"遮蔽单个 turn"**

链路（插件后端与宿主同进程，无需挖进程外）：

1. `plugin.py:57-65` 的 `_get_workspace(request)` → `get_agent_for_request(request)` 拿 Workspace（插件已在用）。
2. `ws.transcript_store`（`workspace.py:248-250`，公开 property）→ `TranscriptCatalog` 实例，实际存在 `ws._service_manager.services["transcript_store"]`（`workspace.py:947`）。
3. `TranscriptCatalog` 用 `storage_id_for(**identity)` 定位会话；`_handles[storage_id]`（`transcript_catalog.py:120`）缓存 `_SessionHandle`，其 `.store` 是 `TranscriptStore`。
4. `TranscriptStore._conn`（`transcript.py:103`）是长期持有、`check_same_thread=False` 的连接；读路径每次新开短连 `_read_connection()`（`transcript.py:131-145`，`ro` + `query_only=ON`）。

结论：

- ✅ 插件可直接通过 `ws.transcript_store.<公开方法>(**identity)` 使用**官方同一句柄**，不必自己 `sqlite3.connect`。catalog 的公开写方法经 `_write_existing()` 代理：`start_turn/commit_turn/finish_turn/fail_turn`、`update_runtime_state/replace_runtime_state`、`find_turn_for_message`、`get_page`、`fork_at_turn`、`delete_session` 等。
- ⚠️ 公开面**没有**"给单个 turn 打 `superseded_at`/`replaces_turn_id`"或"删单个 turn"的方法（`fail_turn` 是标失败非遮蔽）。rewind/delete 要的"遮蔽旧轮"仍不在公开面内——这是"官方句柄可用"与"能安全实现 rewind/delete"的界线。
- ⚠️ 绕过公开面直接动 `store._conn` 需自行承担：`_SessionHandle.active`/`running_turns` 的 lease 记账、`recording_lease`（`transcript_catalog.py:460`）、`validate_database`（`transcript_schema.py:182-192`）、FTS 同步、WAL/SHM 与 catalog handle 释放——即前述改库风险。

**实测：官方库里"显示内容"的实际形态（internal-debug-tools 连宿主进程，只读查询，2026-12-17）**

句柄获取链实测通过：`app.state.workspace_registry.get_agent('default')`（async，经 `run_coroutine_threadsafe` 到主循环）→ Workspace → `ws._service_manager.services['transcript_store']` = `TranscriptCatalog`（catalog 路径 `~/.qwenpaw/workspaces/default/transcript_catalog.db`，`_handles` 当前 2 个活 handle）→ `_handles[storage_id].store` = `TranscriptStore`（`_conn` 未关闭，`check_same_thread=False`）。

当前会话库 `transcripts/6e8605f3-....db` 的实测数据：

| 表 | 行数 | 说明 |
|---|---|---|
| `transcript_turns` | 14 | turn_id 形如 `client:<uuid>`；`status` running/completed；`replaces_turn_id` 全 NULL |
| `transcript_messages` | 401 | `superseded_at` 全 NULL（从未遮蔽过）；字段含 `message_id/ordinal/role/envelope_json/client_message_id/superseded_at` |
| `transcript_blocks` | 401 | `kind=text`，文本真身在此：`payload_json` = `{"type":"text","text":"...","status":"created",...}` |
| `event_log` | 1041 | `message.committed` 761、`recall.entry_committed` 236、`turn.started/completed` 各 14/13 |
| `session_runtime` | 1 | 运行时上下文存于此 |
| `conversation_history` | 159 | scroll/recall 层，与展示历史分离 |

- 一条 user 消息实测：`envelope_json = {"id":"34bb...","metadata":{"qwenpaw_client_message_id":"b24c..."},"role":"user","status":"in_progress","type":"message"}`；正文在 `transcript_blocks.payload_json`。→ `client_message_id` 同时挂在 envelope metadata 与 `transcript_messages.client_message_id` 列，是定位 turn 的可靠键。
- 一条 assistant 消息实测：envelope metadata 含 `after_user_message_id`、`qwenpaw_transcript_position`（ordinal + turn_id）、`qwenpaw_turn_usage`。→ 同一 turn 的 user→assistant 关联就在这两个字段。
- **旧轮隐藏条件的确切 SQL**（`T._VISIBLE_TURN_AT_SNAPSHOT` 常量原文）：`NOT EXISTS (SELECT 1 FROM transcript_turns replacement JOIN event_log terminal ON terminal.turn_id = replacement.turn_id WHERE replacement.session_id = t.session_id AND replacement.replaces_turn_id = t.turn_id AND terminal.event_type = 'turn.completed' AND terminal.seq <= ?)`。即：**要隐藏旧 turn，必须存在 replacement turn 且其 turn.completed 事件的 seq ≤ 快照事件 seq**。单纯给旧消息打 `superseded_at` 不满足此条件——这从实测代码层面否定了"只打标记"那条捷径。

**官方 turn 能否 rewind？—— 没有独立的 rewind 能力，只有 regen 的内置前置回退**

- `prepare_console_regeneration()`（`runtime/console_turn_state.py:89-122`）的 docstring 原文是 "Rewind only the explicitly requested last user turn, in memory"，即**只在内存里回退、且只针对被显式指定的最后一个 user turn**；`Nothing is written until the replacement succeeds`——在替换成功前不落盘。
- 它是 regen 契约 `qwenpaw_regenerate_from` 的一部分，不是独立 API：必须伴随一次新的 `POST /console/chat` 用新回复替换旧轮，不存在「只回退、不重新生成」的官方端点。
- 目标校验严格：目标不是最后一个 user turn 直接 `raise ValueError("The regeneration target is no longer the last turn")`（`:114-116`）；靠文本匹配推断目标被明确禁止（docstring: "Never infer a target from matching text"）。
- 全仓 grep `rewind` 在后端仅此一处（`console_turn_state.py:90`），官方文档无 rewind 端点。**所以插件的 `/rewind [N]` 和 `rewind` 按钮没有官方等价物**——这是插件仍须自己实现的功能，不能靠迁到官方契约替代。P0 **实施后**可正确遮蔽"最后一轮 regen"的旧轮；`/rewind [N]` 仍完全依赖 P2 改库，**P0 不缓解其 UI 残留**。
- `/clear` 只重置运行时上下文（`runtime/backends/execution.py:714-724`），不删展示历史，也不算 rewind。

**旧消息上的 regen 按钮能否走官方？—— 不能，官方只认最后一个 user turn**

- `prepare_console_regeneration()`（`console_turn_state.py:100-120`）从 `context` 尾部倒序找第一个 `role=="user"` 的消息，如果它不是 `qwenpaw_regenerate_from` 指定的目标，直接 `raise ValueError("The regeneration target is no longer the last turn")`（`:114-116`）。
- 因此只有「最后一条用户消息」的 regen 能走官方契约（P0 方案成立）；插件现支持的「任意旧气泡 regen / 用户气泡 regen」没有官方等价物，只能自己实现。这也是 rewind/delete/regen 三者中后两者绕不开直接改 transcript 库的原因。
- 结论落到分工：**P0 只覆盖最后一轮 regen 的修复；旧消息 regen + rewind + delete 归入「自己改数据库」路线（P2）**。P2 的删行可行性实测已确认（见"删行可行"节），但**实施前置的"删事实 vs rebuild"端到端副本实验尚未做**，不是"全部实测完成"。

### P3 · SDK 1.0.0 迁移（换皮不换骨）

- 前提认知：新 SDK 是桥接层不是替代层，`PluginContext` 没有 `register_http_router`（实测 19 个 `register_*`，无此项）；官方迁移文档明确 `register_http_router` 接口保持兼容。
- `plugin.json`：加 `"sdk": {"version": "1.0.0", "capabilities": [...]}`；**`qwenpaw_version.min` 必须改为 `2.3.1` 而非 2.3.0**（P0/P1 依赖 v2.3.1 的 transcript 契约与原生 Turn fork；2.3.0 无原生 fork、官方 fork 仍不复制 transcript）。宿主 `SDK_VERSION=1.2.0`（sdk_version.py），1.0.0 因 major 相同且 ≤ 可兼容；capabilities 是白名单，`commands/config/storage/logging` 写错名会 `SDKCompatibilityError` 拒载。
- `plugin.py`：`register(self, context: PluginContext)` + 模块级 `plugin = Plugin()`；slash 走 `context.register_command(CommandSpec)`（定义在 `sdk.py:941`，内部适配 `register_slash_command` 在 `:944`）；HTTP router 走 `context._api.register_http_router`（私有面，会触发 plugins.check 的 runtime-private-import 告警，属预期）。
- ⚠️ **slash handler 不能"换皮不换骨"（复审致命项）**：`CommandSpec`（commands.py:24-32）字段仅 `name/handler/aliases/help_text/control`，**无 `category`**（现有传 `category="plugin"` 会 TypeError）；handler 签名 `(CommandContext, str) -> CommandResult`，SDK 强制 `isinstance(result, CommandResult)`。插件 3 个保留 handler（rewind/regen/noreply）需改签名与返回值，`ctx.workspace_dir`/`ctx.request` 在 SDK context 中不存在（须改用 `session_id`/`identity`/`storage` 替代获取）。`noreply` 当前是"直接写 JSON + 回系统消息"（reply 副作用型），不是 replace_input；`control=True` 时只能 `action="reply"`。逐条写出 spec 字段、`control=False`，除非真要 replace_input。
- 生命周期：无后台资源，`register()` 只声明；若引入需清理的资源，一律放 `context.on_activate`。
- 前端 `index.js` 不改（`window.QwenPaw` 旧签名兼容）。
- 测试：加 `PluginTestHost` 集成测试（load→register→路由可达），注意 `host.load()` 后插件目录被移出 `sys.path`、`close` 连坐清 `sys.modules` 两个副作用，测试驱动需做快照恢复。
- 验收：`python -m qwenpaw.plugins.check`（private-import 报错是换皮不换骨的既定基线）→ zip 热装（用 Python `zipfile` 逐 `git ls-files` 写相对路径，避免 Zip Slip 与目录拍平）→ 新会话真实对话点按钮。
- 顺序：与 P0 一起改、一次热装；但验收分开记账，避免把迁移成功误判为 regen 修好。

## 六、验收清单

- P0 拆四条：① 新会话（无 JSON）regen 不再 500、能正确遮蔽最后一轮；② 旧气泡 regen 有明确处置（灰掉/提示/走 P2），不抛 ValueError；③ `regenerate_from` 两种契约形态（裸字符串=client id、`{"message_id"}`=id）分别实测；④ failed/cancelled 时旧轮保留 + UI 文案。
- P1：插件不再注册任何 fork 按钮/命令/端点/测试/README 文案（用户气泡 `requestActions` + 助手气泡 `actions` 两处都查），助手气泡只有官方 `GitFork`；新会话分叉后 `ForkBoundary` 显示来源；legacy turn 的 `fork-capability=false` 时按钮禁用/提示。
- P1 后存量：slash 从四个减为 `/rewind`、`/regen`、`/noreply` 三个；HTTP 端点从五个减为**一个**（仅 `http_fork` 下线，regen/delete/get/info 四个保留原职责）。
- P2（实施前置，非本次验收）：端到端副本实验确认"删事实 vs rebuild"——不中和 event_log 会复活；事实级闭集清单与单事务顺序落库后才写实现。
- P3：插件 status=loaded，剩余三个 slash 命令可用（含 SDK handler 改写后），剩余 HTTP 端点可达，前端按钮可见；`plugins.check` 的 private-import 均为已注记的内部依赖。
- 不变量：改完任何一项，**保留的** rewind/regen/delete/find 断言不得回退（fork 测试随 P1 删除/改写，不在此列）。
