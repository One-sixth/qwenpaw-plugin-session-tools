# qwenpaw-plugin-session-tools 项目记忆

## 项目记忆整理规则

- 本文件只放本项目专属的架构决策、API 形态、踩坑与工作流；可泛化的 2.3.1 transcript 机制归小窝知识库《QwenPaw2.3-transcript历史与regen契约.md》。
- 主题章节写现行事实，不写日期流水；演进只进「改进历史」（一行指针，不复制正文）。
- 不记通过测试数（只记 failed）、不记发布状态到正文（版本看 plugin.json/CHANGELOG）。
- 代码/公开文档不写内部人名（用「作者」）。

## 定位

- **路径**：`D:\Data\github_repo\qwenpaw-plugin-session-tools`
- **定位**：QwenPaw 2.3.1 会话管理增强插件——回退（rewind）、重新生成（regen）、删除消息（delete）、静默记录（noreply）。**fork 已全面下线**（改用宿主原生 Turn fork）。
- **使用方式**：WebUI 气泡按钮 + slash 命令（`/rewind` `/regen` `/noreply`）。
- **安装**：`python scripts/build_release.py` 打包 → `qwenpaw plugin install dist/qwenpaw-plugin-session-tools-v<版本>.zip --force` → 刷新页面生效。打包脚本排除 MEMORY.md。

## 架构与通道

```
plugin.json        # 元数据（纯 SDK 1.2.0，qwenpaw_version.min=2.3.1）
plugin.py          # 入口：slash CommandSpec + 4 HTTP 端点 + 身份解析
session_ops.py     # 核心：erase_and_rewind 抹除内核 / 消息定位 / legacy JSON 操作
frontend/index.js  # WebUI：按钮注册、getLocator 双键定位、普通重发
```

- **HTTP 端点**（5 路由）：POST `/rewind`、`/regen`，DELETE `/message`，GET `/message`、`/info`。
- **身份解析**：`session_ops.resolve_identity()` 从宿主 ChatSpec 取真实 (user_id, channel)，不依赖已废弃的 `window.current*` 兜底；前端 `callApi` 用原生 fetch + `X-Agent-Id`（禁用 `host.fetch`，会拼出 `/api/api/`）。
- **slash 非 console 通道**：`ctx.identity` + `ctx.workspace_ops._directory_async()` + 自建 `TranscriptCatalog`；regen 走**后端两段式**（后台 task：`session_idle` 轮询等静止 → 抹除 → 全新 client id 新请求 drain），不走 `replace_input`（会在被抹 turn 里重发、抛 transcript turn does not exist）。
- **slash regen 失败兜底**：走 `ws.channel_manager.send_text`（`send_event` 会静默丢错误文本）；drain 逐项查 `AgentResponse.status`，Failed/Cancelled 发可见提示（宿主把它们 yield 不抛）；抹除前复核 target 仍是 context 末条 user，ack 后有新消息则放弃抹除防误删。失败提示是 console 内存推送 store（60s 过期、不写 transcript），非持久。
- **slash regen 发信后自动刷新（已真机确认生效）**：stage2 发信后 `finally` 推专用气泡 `[SessionTools刷新]\nchat_id=<真UUID>`（`_push_refresh_bubble`，find_chat_matches 反查、失败写 unknown 不降级）。气泡写**按会话 channel** `stq:<chat_id>`；前端只对当前 URL chat_id 对应 channel 做 `take` 消费（读走即移除），按专用头部识别 + 尾行 chat_id 命中当前会话才 reload。各页面只 take 自己会话的、互不抢。本插件只处理专用头部，其他插件通知不读不消费。后端没发信的路径（idle 超时/ack后新消息/抹除失败/提示词空）不推气泡。
  - **宿主 store 机制**：`console_push_store` 是后端单进程模块级 `_list`，`take(key)` 是队列语义（取走即删、多页面共享），`get_recent()` 非消费读所有 key；超时 60s（`_MAX_AGE_SECONDS`，读取时 prune）+ 500 条上限。前端 `PROBE_MS=5000`（5s 扫一次减少请求，远小于 60s 不过期）；`document.hidden` 时暂停轮询、`visibilitychange` 回前台立刻补一次。
  - 三条废弃路径（勿回退）：全局单 channel（多页面抢通知丢目标页）、非消费 get_recent+sessionStorage/saveSeen（循环刷新 = process/agent-tools「多一次刷新」根因）。演进细节见本文件「改进历史」阶段四。


## 字段与语义

### 消息定位（client_message_id + turn_id 双键）
- 前端 `getLocator(ctx)` 返回 `{client_message_id, turn_id}`，两键至少一个即放行；都无才报「该消息无可定位标识（旧迁移轮次）」。两键优先从同一条消息对象取（`input[0]` 先于 `output[0]`），所有 dict 访问带守卫并 `trim()`。
- 新会话：顶层 `qwenpaw_client_message_id` 或 `turn_id="client:<cid>"` 剥前缀，两键同指一轮（`transcript_turns.turn_id = "client:" + client_message_id`，实测同域）。
- **legacy 老会话**：cid 藏嵌套 `input[0].metadata.metadata.qwenpaw_client_message_id`（顶层恒无 cid），`qwenpaw_transcript_position.turn_id` 形如 `legacy:11` 原样上传。全库按 realpath 去重 519 库：legacy user 872 中嵌套 cid 231（主工作区 148 / 次工作区 83）、无 cid 641、顶层 0；其中 22/148（14.9%）有嵌套 cid 但已被压缩摘出 context。
- 端点参数：rewind/delete/inspect 用 `client_message_id` + `turn_id`，regen 用 **`regen_client_id`** + `turn_id`；400 校验逐端点放宽为「定位参数 or turn_id」。
- 归一化与共享归属校验：`_norm_cid` 去空白并剥 `client:` 前缀、`_norm_tid` 去空白（纯空白视为未提供），4 端点入口同样 strip；`_verify_locator_ownership` 由抹除内核 step1 与 `get_message_from_transcript` 共用，保证两键冲突在两个内核判定一致。比对的是 `transcript_turns.turn_id` 同域（`find_turn_for_message` 返回），禁裸字符串比较 cid 与 turn_id（宿主 turn_id 有 `client:`/`delivery_id:`/`turn_id:`/`regenerate:`/`turn:` 五种形态）。
- `erase_and_rewind` step1：`turn_id` 给定时跳过 `find_turn_for_message`，复用 step3 `seq_by_turn` 判存在（不在事务外读 `store._conn`）；step4/5 不变，step6/step10 见下方「纯 UI / 命令 turn 分支」。
- `original_id` 已全面废弃（服务端回填、新消息到达时尚未就绪——用户实测必须刷新才出现）。legacy JSON 路径整体砍掉。
- 宿主 `find_turn_for_message` 只接受 `message_id`/`client_message_id` 两参数，无 `turn_id` 参数；client id 的 `ORDER BY created_at DESC LIMIT 1` 符合重发"截在最后一次"语义。重复 cid 下插件静默取最新（官方对非末条报错拒绝）——行为放宽非 bug。
- 压缩前或已摘出 context 的轮次由下方 step6a 压缩边界闸统一显式中止，不猜下标；身份解析兜底仍属独立议题。
- slash `/rewind`/`/regen` 目标从**当前 context 里带 cid 的 user 消息**选（`list_context_user_rounds()`，旧→新、排除压缩摘要那条无 cid 的 user），与气泡按钮口径一致；早期版本从 transcript 全历史倒数，压缩后选中 cid 已不在 context 的消息 → 抹除 step6 报「client id 缺失」。`rewind N` 超出可退轮次提示「已被上下文压缩」并列当前可退轮次。

- 历史已删除：整套时间定位 machinery + 死 helper + SessionOperator 全类（v2.12.0）。

### 抹除内核 erase_and_rewind（全抹除方案，核心）
- 统一内核在 `_lease` + `store._transaction()`（RLock + BEGIN IMMEDIATE，可重入）内：
  `find_turn_for_message`（助手 msg id 也能定位）→ 无 running turn 检查 → 删 `projection_turn_usage`（FK 依赖）→ 按 turn_id 删 `event_log`（保留 `turn_id=NULL` 的 session.created / runtime.committed）→ `rebuild_projections` → **最后** `replace_runtime_state` 真截断 context。
- **顺序铁律**（副本实验坐实）：删 event → rebuild → 最后替换 state_json；先截断再 rebuild 会被 revision 覆盖。
- **两种模式**：regen/rewind = 截断到目标之前（`ctx[:cut]`，目标及之后全抹）；delete = 挖掉单轮（`ctx[:cut]+ctx[ctx_end:]` 保留前后）。
- **逐字段清理**：**`agent.state.summary` 必须保留，绝不清空**（作者裁定：/compact 驱逐旧 context 后它是唯一完整保留被驱逐上下文的摘要，清空会引入灾难；旧「防 stale summary 注入模型」理由已废弃）；`agent.scroll` 清掉陈旧指针让宿主重建，但**保留 dict 形态的 `scroll.continuation_summary`**（Scroll 压缩摘要，宿主 `manager._source_backed_previous_summary` 按 covered_seq 自行校验证据；一刀切 pop 会让 `/compact_str` 报 No Continuation Summary）；`middle_context.qwenpaw_auto_memory_turn_state` 清；`reply_context.reply_id` **删键**（必填 str、default_factory 补新 id——设 None 会触发 `AgentState.model_validate` 的 string_type 错误 → UNKNOWN_AGENT_ERROR）。
- **rebuild 与 revision**：宿主 `rebuild_projections` 从最后一个 `runtime.committed` revision 恢复 `session_runtime.state_json`（直接改 state_json 而不写 revision 会被覆盖）；抹除 step8 只删带 turn_id 的 event，保留 `turn_id=NULL` 的 runtime 事件，所以删除前的最新摘要 revision 会被正常恢复并由 step10 写回。
- **纯 UI / 命令 turn 分支**：两条路径共用判据 `is_command_turn`（目标 user 首条 str text block 以 `/` 开头，如 `/compact`、`/compact_str`、`/history`，且 `target_cid` 非空、不在 context）——命令气泡从不进模型 context，命中时置 `ui_only_turn=True`，只做 event 删除 + `rebuild_projections`、**跳过 step10**，context 与双摘要原样保留。`include_after=False`（delete）：`is_command_turn` 即为纯 UI 分支。作者裁定 `include_after=True`（rewind/regen）按原语义抹除目标及之后所有 turn：先对抹除范围所有 user cid 与 context 求交，`hits` 非空则必须取 `cut=min(hits)`、`ctx_end=len(ctx)` 真截断（两路交叉复审 BLOCKER 护栏不放松）；**仅 `hits` 为空且 `is_command_turn=True`**（典型如末尾 `/compact_str`、`/history`，其后无真实轮在 context）才跳过 step10；非命令条目 `hits` 为空仍显式报「client id 缺失」中止、零删除。regen 成功后按原语义重发目标命令原文（前端零改动）。
- **压缩边界显式护栏（step6a，作者裁定）**：`event_log` 无压缩事件，`scroll.continuation_summary.covered_seq` 是持久 sequence 而非 transcript `turn_seq`；故用当前 context 带 cid 的真实轮反查 `transcript_messages.client_message_id → turn_id`，经 `seq_by_turn` 取最小 `turn_seq` 作窗口起点。同 cid 多 turn（宿主 regenerate 复用 cid、`find_turn_for_message` 按 `created_at DESC` 取最新）须**每 cid 取最大、再跨 cid 取最小**；取 min 会放宽边界放过压缩前旧 turn。`target_seq < ctx_min_seq` 或 `ctx_min_seq is None` 一律显式中止、零删除，三条路径与纯展示分支共用；绝不引入时间字段/猜下标/文本相似度。副本反例 `legacy:9` 伪装 `/compact` 曾抹 7 turn、context 8→1，已拦住。
- **cut 反向末匹配**（对齐官方 `console_turn_state.py:104`，client id 重复时不多删）；running 终态含 `turn.excluded`；state 字段结构异常显式抛错（禁止静默兜底）。
- **完全移除回退**：无遮蔽 helper、无官方契约分支、无 `regenerate_from`、无开关；legacy 会话 regen 也物理删 JSON。

### 查看消息（get_message_from_transcript）
- 两键都给时先经 `catalog._lease` 调 `_verify_locator_ownership`（与抹除内核同一校验），不一致抛 `ValueError` → 409；归属一致后按 `turn_id + ordinal==0` 取该 turn 首条 user，不再「cid 优先 / tid 兜底」二选一短路。仅 cid 时按顶层 → `metadata.metadata` 嵌套精确匹配；仅 `turn_id` 时同 `turn_id + ordinal==0`。
- `catalog.get_page` 按 `next_before` 翻页，上限 1000 页；宿主受 `max_bytes=2MB` 限制每页约 40 条（长会话 a5c558a7 共 257 页、旧 100 页上限真实 404），耗尽上限显式抛 `ValueError`（→ 409），不静默伪装 404。
- 全部 dict 访问带守卫；未命中或多命中返回 `(None, None)`（端点回 404），异常不吞成 404；`index` 为跨页全局消息下标 `seen + j`。

### 双数据面（为什么必须改两处）
- UI 气泡：`transcript_turns/messages/blocks` 投影（源自 event_log rebuild）；模型 context：`session_runtime.state_json`（`SessionLoadHook` 每请求读）。只改前者 = 掩耳盗铃。

## 测试与锚点

- `test_find_message.py`（pytest + asyncio）：覆盖 turn 边界、content 清洗、state 字段清理（含 `AgentState.model_validate` 守门）、抹除内核防御分支、context 切分（delete 保留后续轮）、查看消息分页检索、slash 参数、身份解析。跑法：`D:\Software\miniconda3\envs\qwenpaw\python.exe -m pytest test_find_message.py -q`。
- 关键回归测试：`TestTruncatedStateLoadable`（防 reply_id=None 崩溃）、`TestSplitContextForErase`（防 delete 中间轮过度截断）、`TestGetMessageFromTranscript`（防回到时间定位）。
- `test_regen_stage2.py`：覆盖 slash regen 后台两段式（idle 判据 SQL、send_text 兜底、全新 cid、request_context 干净、两条 HIGH：ack 后新消息放弃抹除 + Failed/Cancelled 提示、idle 超时/prompt 空/抹除重试次数）。
- `test_legacy_locator.py`（pytest）：step1 `turn_id` 直查与不存在 turn、running 护栏顺序、两键同/异 turn 与 `regenerate:` 形态、4 端点 400/透传契约。`test_frontend_locator.js`（node）：直接加载 `frontend/index.js` 真实源码块跑 `getLocator` 13 例。`test_ui_turn_and_summary.py`：纯 UI/命令 turn 跳过 context 截断（delete 单轮与 rewind/regen 范围 hits 为空两路径）、`continuation_summary` 保留、真实轮 cid 缺失仍中止（delete 与 range 两分支）。`test_compact_boundary.py`：边界闸（命令/真实轮越界中止且零删除、边界无法确定中止、边界上放行、同 cid 多 turn 取最新再跨 cid 取最小）。
- 方案与取证文档：`docs/改进方案-抹除式历史回退.md`（4 路复审 + 副本实验 + 实施顺序）；`docs/改进方案-QwenPaw2.3适配与SDK迁移.md`（P0~P3 历史）；`docs/改进方案-slash-regen后台线程两段式.md`（两段式收敛 + 两路复审 + 两 HIGH 修复）；`docs/改进方案-legacy老会话定位修复.md`（嵌套 cid + turn_id 兜底、两路复审收敛）；`docs/改进方案-纯UI气泡删除与摘要保留.md`（命令 turn 分支 + scroll 摘要保留）；`docs/改进方案-纯展示条目支持rewind与regen.md`（范围 hits 为空且命令 turn 跳过 step10）；`docs/改进方案-压缩边界显式护栏.md`（step6a 边界闸与 regenerate 同 cid 多 turn 方向）。

## 已知边界

- **recall 残留（可接受）**：`conversation_history` / 独立 history.db 仍含被抹原文（`recall.entry_committed` 是 null turn_id，按 turn_id 删 event 波及不到）。非自动注入模型，仅 recall/FTS 检索可见。
- **物理删不可逆**：抹除是事实级删除，无遮蔽可逆性；操作前确认无 running turn。
- ~~**slash running 自锁（待真机确认）**~~ **已证伪（副本 E2E）**：slash 返回 reply 后虽 `skip_agent=True`，`recorder.start()` 已开的 turn 仍在 `workspace.py:616-655` 的 `finally → settle() → recorder.finish("completed")` 瞬间收尾（不跑 LLM）；故会话很快静止，`session_idle` 轮询可见。无需豁免标志。
- **前端 reload 时序（既有行为）**：regen 后定时 reload 可能掐断长于 3.5s 的 SSE 回复；真机若发现新回复被截断再单独修。
- **sqlite 耦合**：内核依赖宿主私有 API（`_lease`/`_conn`/`rebuild_projections`），宿主升级需复检。

## 待定工作

- **可选补充测试（非阻断，真机主路径已通过）**：连续多次 regen、助手气泡 regen、delete 中间轮、查看消息按钮弹 JSON。（两段式 + 自动刷新的真机确认结论已记入「改进历史」阶段四。）
- **受损会话备份**：`8563c27a...db.bak-replyid-fix`（reply_id=None 崩溃修复前），确认稳定后可清理。

## 改进历史

- **阶段一 · 2.3.1 适配（v2.7.0~v2.10.2，2026-12-17~18）**：2.3.1 架构把历史权威源换 append-only transcript，旧 JSON 操作打挂。P0 regen 原生契约、P1 fork 下线、P2 逻辑遮蔽、P3 纯 SDK、slash 完整功能——全部完成。细节见 CHANGELOG v2.7~v2.10 / 方案文档 SDK 迁移篇。
- **阶段二 · 全抹除方案（v2.11.0，2026-12-18）**：作者否决遮蔽（掩耳盗铃），4 路子 agent 对抗复审 + 副本实验 + 真机修复闭环；抹除内核、去回退、reply_id 崩溃修复、查看消息按钮、纯 original_id 定位全部完成。细节见 `docs/改进方案-抹除式历史回退.md` / CHANGELOG v2.11.0。
- **架构错位认定 / client id 双端可见实测（2026-12-18）**：见知识库《QwenPaw2.3-transcript历史与regen契约.md》。
- **阶段三 · slash regen 后端两段式（v2.12.1，2026-12-19）**：修 slash `/regen` 抹除后 replace_input 重发卡死。方案收敛（用户定调）+ 两路子 agent 复审（C=CONCERNS 两条 HIGH、D=CONCERNS）+ 逐条抽验 + 副本 E2E 闭环；`session_idle` 带 session 过滤、send_text 兜底、drain 查 status、抹除前复核末条 user。细节见 `docs/改进方案-slash-regen后台线程两段式.md` / CHANGELOG v2.12.1。
- **阶段四 · 发信后自动刷新（v2.12.2，2026-12-19）**：用户定调把刷新信号交给后台发信线程（发信后不管成功失败推特殊气泡），前端识别即刷新。刷新消费语义三次演进（全局单 channel → 按会话 channel、非消费 → take 消费、1s → 5s + 后台暂停）定稿；两段式 + 自动刷新均**作者真机确认生效**。两路复审 E=CONCERNS / F=BLOCKER（循环刷新，已修）；细节见 `docs/改进方案-slash-regen后台线程两段式.md` / CHANGELOG v2.12.2。
- **阶段五 · legacy 老会话定位修复（2026-12-22）**：`getLocator` 双键 + 4 端点 `turn_id` + step1 归属校验，两路复审修净 4 个缺陷。见 `docs/改进方案-legacy老会话定位修复.md`。
- **阶段六 · 纯 UI 气泡删除与压缩摘要保留（2026-12-22）**：命令 turn 单轮分支跳过 state；`agent.state.summary` 与 `scroll.continuation_summary` 双保留；两路复审修净 `include_after=True` 漏截断 BLOCKER。见 `docs/改进方案-纯UI气泡删除与摘要保留.md`。
- **阶段七 · 纯展示条目支持回退与重新生成（2026-12-22）**：`is_command_turn` 两路径共用，范围 `hits` 为空且命令 turn 跳过 step10；作者裁定抹除到末尾、regen 重发原文。见 `docs/改进方案-纯展示条目支持rewind与regen.md`。
- **阶段八 · 压缩边界显式护栏（2026-12-22）**：step6a 按当前 context 带 cid 真实轮反查 transcript，同 cid 取最新、跨 cid 取最小 `turn_seq` 作边界，越界或无法确定即显式中止；两轮复审 CONCERNS→SAFE，真机确认无法回退到边界之前。见 `docs/改进方案-压缩边界显式护栏.md`。

## 约定

- 方案与实施分离：改动先写 `docs/改进方案-*.md`，经复审后才动代码；热装前先打包、等用户安排时间。
- 不擅自 git commit（全局规则；作者明确要求走发布 GitHub 流程时按《本地发版流程》执行）；代码/公开文档不写内部人名（用「作者」）。
- 记忆纪律：不记通过测试数（只记 failed）、不记发布/版本状态到正文（版本看 plugin.json/CHANGELOG）；带日期的实测数据注明来源与库文件，不同快照数字不一致不算矛盾。
