# 改进方案：legacy 老会话消息定位修复（client id 嵌套 + turn_id 兜底）

> 状态：**已实施并交叉复审修净（单测、前端用例与真实库副本回归通过）**。
> 方案阶段两路子 agent 复审 C/D 均 CONCERNS、无 BLOCKER；实施后两路交叉复审
> A=SAFE / B=CONCERNS，B 路 4 个缺陷逐条抽验收敛并复验通过。
> 作者指定目标老会话 `38fc08ef-0c4c-4127-af40-69cc84b4bc5f`
> （`http://127.0.0.1:8088/chat/38fc08ef-0c4c-4127-af40-69cc84b4bc5f`），
> `session_id=1795981314974-0ypxhoe`，`user_id=default`，`channel=console`。
> 基线 QwenPaw `2.3.1`，插件当前 `frontend/index.js` + `plugin.py` + `session_ops.py`。
> 只读实测已坐实根因；本方案不改抹除内核 step4/6，不引入时间或文本匹配。

## 一、根因：不是缺定位键，是气泡侧的键藏深了一层

目标会话 11 个 turn 全为 `legacy:1..11`（全 completed），context 19 条（10 user + 9 assistant，从 `legacy:2` 起，`legacy:1` 已被压缩摘出）。

**气泡侧（宿主 `app/chats/utils.py:717-727` 构造 + `transcript_paging.py:447-463` 投影）**：
- `input[0].metadata` 顶层 keys = `finished_at`、`metadata`、`original_id`、`original_name`、`timestamp`；
  `qwenpaw_client_message_id` 位于**嵌套子对象** `input[0].metadata.metadata`。
- `input[0].metadata.qwenpaw_transcript_position` = `{turn_id: "legacy:11", turn_seq: 11, ordinal: 0}`；
  `output[0].metadata.qwenpaw_transcript_position` = `{turn_id: "legacy:11", turn_seq: 11, ordinal: 1}`。
- 插件 `getRegenClientId`（`frontend/index.js:122-141`）只有两条路径：
  顶层 `input[0].metadata.qwenpaw_client_message_id`，以及助手气泡 `turn_id` **必须以 `client:` 开头**再剥前缀。
  对 legacy 轮两条都落空 → 前端恒报「找不到消息 ID」。

**后端侧（键一直都在）**：
- `transcript_messages.client_message_id`：`legacy:2..11` **10/10 有值**（`legacy:1` 为 NULL）。
- `session_runtime.state_json.agent.state.context` 中 user 消息的 `metadata.qwenpaw_client_message_id`：
  **10/10 与上述同值命中**（ctx 下标 0, 2, 4, 6, 8, 10, 12, 13, 15, 17）。
- 全库 legacy user 消息分布（按 realpath 去重 519 个库：主工作区 497 + 次工作区 22）：
  | 范围 | legacy user | 嵌套 cid | 顶层 cid | 无 cid | 嵌套 cid 但不在 context |
  |---|---|---|---|---|---|
  | 主工作区 | 763 | 148 | 0 | 615 | 22 / 148 = 14.9% |
  | 次工作区 | 109 | 83 | 0 | 26 | 0 / 83 |
  | 合计 | 872 | 231 | 0 | 641 | 22 / 231 = 9.5% |

  即 legacy 迁移消息**从未有过顶层 cid**，嵌套是统一结构。

**只读全链路验证（`legacy:11`，`cid=173c40e6-c13c-4b0a-88df-1a3b750d13bd`）**：
`find_turn_for_message(client_message_id)` → `legacy:11`；step4 反查 `target_cid` → step6 在 context 命中 `cut=17`，
`include_after=True/False` 均为 `erase_turns=['legacy:11']`，抹除后 context 长 17。
catalog 三元组 `('1795981314974-0ypxhoe', 'default', 'console')` 精确命中，身份解析无问题。

结论：抹除内核 step1（定位 turn）与 step6（切 context）的**后端数据契约本就成立**，缺口只在
「前端取不到键 → 传不出参数」以及「step1 不认 `legacy:N` 形态的 turn_id」。

## 二、方案设计

### 前端 `frontend/index.js`

把 `getRegenClientId(ctx)` 改为 `getLocator(ctx)`，返回 `{client_message_id, turn_id}`：

- 所有取键路径加 `isinstance(dict)` 守卫，取到的字符串 `trim()` 后判空；
  `client_message_id` 与 `turn_id` **优先从同一条消息对象取**（`input[0]` 先于 `output[0]`），
  避免跨元素组合出相互冲突的两键。
- `client_message_id` 取键顺序：
  `input[0].metadata.qwenpaw_client_message_id` → `input[0].metadata.metadata.qwenpaw_client_message_id`
  → 同条消息 `qwenpaw_transcript_position.turn_id` 以 `client:` 开头时剥前缀；
  取到的 cid 本身若带 `client:` 前缀也对称剥取（交叉复审修复）。
- `turn_id` 取键顺序：
  `input[0].metadata.qwenpaw_transcript_position.turn_id` → `output[0].metadata.qwenpaw_transcript_position.turn_id`，
  **原样上传，不剥前缀**（`legacy:11` 传 `legacy:11`；新会话 `client:<uuid>` 也照传）。
- 四个按钮调用点（`makeRewindButton` / `makeDeleteButton` / `makeRegenButton` / `makeInspectButton`）
  改判据为「`client_message_id` 与 `turn_id` 至少一个」；两者都无才报错，文案改为
  「该消息无可定位标识（旧迁移轮次）」以消除「等几秒或刷新」的误导。
- 请求 params 增加 `turn_id`（`client_message_id` 可为空字符串；`callApi` 会丢空串，故无需补空）。
  各端点参数名保持现状不重命名：rewind/delete/inspect 用 `client_message_id`，regen 用 `regen_client_id`。
- regen 成功后的重发链路不改；副本回归须额外比对 `rewound_content` 与实际 POST `/console/chat` 的
  `input[0].content`（`plugin.py:215-220` 中前端 `regen_content` 优先于后端原文）。

### 后端 `plugin.py`

四个端点补 `turn_id: str = Query(default="")`，**逐端点写清校验与透传**：

| 端点 | 现有定位参数 | 400 校验放宽为 | 透传 |
|---|---|---|---|
| `POST /rewind` (`:140`) | `client_message_id` | `client_message_id or turn_id` | `client_message_id=..., turn_id=...` |
| `POST /regen` (`:181`) | **`regen_client_id`** | **`regen_client_id or turn_id`** | `client_message_id=regen_client_id, turn_id=...` |
| `DELETE /message` (`:249`) | `client_message_id` | `client_message_id or turn_id` | 同左 + `turn_id` |
| `GET /message` (`:286`) | `client_message_id` | `client_message_id or turn_id` | 同左 + `turn_id`；404 文案改为「未找到消息，请确认消息标识或刷新页面后重试」 |

> `http_regen` 的参数名是 `regen_client_id` 而非 `client_message_id`，不可四处照抄同一校验，否则所有 regen 回归 400。

`GET /info` 与 slash 命令链路不改（slash 从 context user 取 cid，这类老会话本就有 cid）。

### 后端 `session_ops.py`

`erase_and_rewind` 增加 `turn_id: str = ""` 参数：

- **step1（两键一致性 + 定位）**：
  - 两键都给定时，**必须校验归属一致**：用 `store.find_turn_for_message(session_id,
    client_message_id=<cid>)` 反查 cid 指向的 turn，与给定 `turn_id` 比对；不一致返回显式
    `ValueError` / 409，禁止静默选其一。**禁止裸字符串相等比较**（宿主 turn_id 形态有
    `client:` / `delivery_id:` / `turn_id:` / `regenerate:<cid>:<uuid>` / `turn:<uuid>`，
    `transcript_recorder.py:363-384`，裸比较会对新会话 assistant 气泡大面积误报）。
  - 校验通过后，或仅给 `turn_id` 时：跳过 `find_turn_for_message`，**复用 step3 已有的
    `seq_by_turn.get(str(turn_id))` 作为存在性判据**；不在其中则报「目标 turn 不在
    transcript_turns 中」。禁止在事务外直接访问 `store._conn`（`_transaction()` 用
    `self._lock` + `BEGIN IMMEDIATE`，事务外并发读同一连接线程不安全）。
  - step2 running 检查保持在 `with store._transaction()` 内最前，顺序不变。
- **step4 / step5 / step6 全部不改**：step4 已按 `(session_id, target_turn, role='user')` 反查
  `message_id` 与 `client_message_id`，step6 用该 `target_cid` 在 context 中反向末匹配定位 `cut`。
- **护栏保持**：无 running turn 检查、`mask:` 排除、找不到 `cut` 显式中止（不猜下标）。

共享归一化与归属校验（`session_ops.py`）：
- `_norm_cid` 去空白并剥 `client:` 前缀、`_norm_tid` 去空白（纯空白视为未提供）；
  4 端点入口也做同样 strip，消除空白参数误报 409。
- `_verify_locator_ownership(store, session_id, cid, tid)` 由抹除内核 step1 与
  `get_message_from_transcript` 共用，保证同一对两键在两个内核判定一致。

`get_message_from_transcript` 增加 `turn_id: str = ""`：

- 早退护栏为 `if catalog is None or (not cid and not tid): return None, None`。
- **两键归属校验**：两键都给定时经 `catalog._lease` 调用 `_verify_locator_ownership`，
  不一致显式抛 `ValueError`（→ 409），不静默返回任一回合的消息。
- **按阶段精确匹配**（交叉复审修复：取消「cid 优先 / tid 兜底」二选一短路）：
  - 两键都给且归属一致：按 `pos.get("turn_id") == tid` **且 `pos.get("ordinal") == 0`**
    取该 turn 首条 user（该 turn 多条 assistant 共享 turn_id，不限定会误中片段）；
  - 仅 cid：按归一化 cid 精确找，兼容顶层 `metadata.qwenpaw_client_message_id` 与
    嵌套 `metadata.metadata.qwenpaw_client_message_id`；
  - 仅 turn_id：同上 `turn_id + ordinal==0`。
- `get_page` 按 `next_before` 翻页，上限 1000 页（实测长会话 a5c558a7 因宿主
  `max_bytes=2MB` 每页约 40 条、共 257 页，旧 100 页上限会真实 404）；
  耗尽上限显式抛 `ValueError`（→ 409），不静默伪装 404。
- 所有 `meta` / `pos` 访问加 `isinstance(..., dict)` 守卫；未命中或多命中返回
  `(None, None)`，异常不被吞成 404；`index` 为跨页全局下标 `seen + j`。

## 三、明确不改的范围

- 不改 `session_ops.py` 抹除内核 step4/6、不改 `_truncate_state_fields`、不改事务顺序。
- 不引入 `created_at` / `metadata.timestamp` 换算、不引入 `turn_seq` 相对位移、不引入文本匹配。
- 不做身份解析兜底改造（目标会话三元组精确命中；fork/wechat 的 `_resolve_catalog_row`
  问题属独立议题，不在本次范围）。
- 不做数据迁移、不补写顶层 cid、不改宿主代码。
- 纯 UI 展示气泡（如 `/compact_str`，transcript 有 turn 但不进 context）属独立场景，不在本次范围。

## 四、边界与风险

- **压缩前轮次**：目标会话 `legacy:1`（cid=NULL、不在 context）按预期在 step6 显式中止；
  这与「只处理模型上下文部分」的原则一致，不是缺陷。
- **无 cid 的 legacy 轮（全库 641 条）**：前端可凭 `turn_id` 传到后端，step1 定位到 turn，
  但 step6 的 context 内无 ID 锚 → 显式中止，不猜下标。这类轮次需另案处理。
- **有嵌套 cid 但不在 context（22/148，14.9%）**：属压缩摘出，同样在 step6 显式中止。
- **两键冲突**：按 §二 step1 的归属校验显式报错，禁止静默二选一；禁止裸字符串比较。
- **物理抹除不可逆**：回归只在副本库进行；真库操作前确认无 running turn。
- **WAL / 跨进程**：写前确认 `session_idle`；不改现有事务语义。

## 五、测试与验证计划

- 单元测试（Python 侧 `test_find_message.py` / `test_erase_core.py` / `test_regen_stage2.py`）：
  - `erase_and_rewind(turn_id="legacy:11")`：`include_after=True` 与 `False` 的 `erased_turns` 与 `cut=17`；
    不存在的 `turn_id` 报错且无 DELETE；running 护栏仍在 DELETE 前。
    ⚠️ `test_erase_core.py:42-70` 的 `_FakeConn.execute` 对 `"FROM transcript_turns"` 只支持
    `fetchall()`，复用 `seq_by_turn` 方案可避免改夹具。
  - 两键一致性：同 turn 放行、异 turn 显式报错；`client_message_id=<uuid>` +
    `turn_id=regenerate:<uuid>:<x>` 不误报。
  - `get_message_from_transcript`：嵌套 cid、turn_id-only（`ordinal==0`）、两键优先级、
    无 `qwenpaw_transcript_position` 的消息（`test_find_message.py:448-472` 的 `_msg()`）、翻页边界。
  - 4 端点 Query 名与 400/404/409 契约（尤其 `regen_client_id` vs `client_message_id`）；
    `test_find_message.py:494-499` `test_no_client_id_returns_none` 仍需保持 `get_page` 未被调用。
  - 前端 `getLocator` 纯函数单测：顶层 cid / 嵌套 cid / `client:` 剥离 / `legacy:N` /
    `regenerate:` 与 `delivery_id:` / `metadata.metadata=null` / 空 `input`、`output` / 空白 `turn_id`。
- 副本库回归：复制 `38fc08ef-0c4c-4127-af40-69cc84b4bc5f.db`（含 -wal/-shm）到临时目录，
  以 `legacy:11` 分别跑 rewind / delete / regen，校验 context 长度（19→17）、`summary` 清空、
  `scroll` pop、`reply_context.reply_id` 删键、被抹 turn 不再出现在 `transcript_turns`、
  以及 regen 重发 content 与 `rewound_content` 一致。
- 真机确认：热装后在目标会话点四个按钮各一次，观察 toast 与库内变化（需作者安排时间）。

## 六、实施顺序

1. 本方案（两路复审 HIGH 项已收敛）。
2. 前端 `getLocator` 与四按钮调用点，同步更新过时注释头。
3. 后端 4 端点 `turn_id` 参数、逐端点校验与透传。
4. `session_ops.py` step1 归属校验 + `seq_by_turn` 判据，`get_message_from_transcript` 两阶段匹配。
5. 单测 + 副本库回归 → 打包热装 → 真机确认。

---

*本文档只描述方案，不含实施记录；代码/公开文档统一用「作者」。*
