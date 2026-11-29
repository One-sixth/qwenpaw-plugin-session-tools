# qwenpaw-plugin-session-tools 项目记忆


## 项目概览

- **路径**：`D:\Data\github_repo\qwenpaw-plugin-session-tools`
- **定位**：QwenPaw 会话管理增强插件：回退对话、分叉会话、重新生成回复、删除消息、静默记录
- **版本**：v2.6.5（2026-11-29）
- **使用方式**：WebUI 按钮（消息气泡下方）+ 控制台命令（`/rewind`、`/fork`、`/regen`、`/noreply`）
- **安装**：`python scripts/build_release.py` 打包 → `qwenpaw plugin install dist/qwenpaw-plugin-session-tools-v<版本>.zip --force`，热安装后 Ctrl+F5 刷新生效（2026-11-10 起改用 zip 包安装，与 pro 一致；打包脚本含 MEMORY.md 泄漏自检）

## 架构

```
plugin.json        # 插件元数据
plugin.py          # 入口：slash 命令注册 + HTTP API
session_ops.py     # 核心操作：会话文件读写、消息查找
frontend/index.js  # WebUI：按钮注册、API 调用
```

## 核心设计

### 消息定位：original_id 优先，created_at 按角色定位（v2.5.3）
1. 优先 `ctx.data.input[0].metadata.original_id` / `output[0].metadata.original_id`（UUID）→ 按 session 文件 `msg.id` 精确匹配
2. 回退 `ctx.data.created_at` → `find_message_by_created_at()`：统一转 Unix 秒数比较，**不同角色不同方法**：
   - **assistant（v2.5.3）：区间匹配**——msg.created_at ∈ [created_at, completed_at + 1s] 且 role=assistant。
     数学依据：助手消息顶层 created_at（首段保存时刻）必然落在 [发送, 完成] 区间内，区间随生成时长自适应，
     实测漂移 8.8s（固定窗口 ±3s 失效）轻松覆盖。右边界 +1s 容差（`RANGE_END_TOLERANCE`）防 completed_at
     整秒截断缝隙（快回复首段保存距完成 <1s）；左边界不放宽（同为向下截断，放宽可能框进上一轮助手消息）。
     **completed_at 缺失/空白/不可解析 → ValueError 提示开发者**（正常情况前端按钮上下文必携带，官方改结构才缺）。
   - **user：渐进窗口 ±1s → ±2s → ±3s**（模块常量 `TIME_MATCH_TIERS`，气泡时间戳与写盘时间常有 1~3 秒漂移），**每层先按 role 过滤再判定**：0 条扩窗 / 1 条命中 / ≥2 条 409；role 由前端 `getBubbleRole(ctx)` 判断（input[0]→user、output[0]→assistant）
3. 多匹配返回 `409 Conflict`；未找到返回 `404`（提示刷新网页）
4. **流式中刷新的死区（v2.5.4）**：提交后 agent 输出中刷新网页，user 气泡可能既无 `original_id`
   且 `created_at=0`（消息尚未持久化）→ 前端五按钮检测 `created_at` 为 0 直接提示等待刷新，
   不发后端请求

### 并发防护（v2.5.0）
- **expect_count 乐观校验**：`_update_content(expect_count=N)` 写入前重读磁盘，条数不符抛 `SessionChangedError` → 409，杜绝 agent 追加消息被静默覆盖（作者曾因此丢过整个上下文）
- **方案 B 主动停流**：**全部四个 WebUI 按钮操作（rewind/regen/delete/fork）** 入口先 `_stop_session_stream()`——`chat_manager.get_chat_id_by_session` 反查 chat_id → `task_tracker.request_stop`（task.cancel + await 真停，幂等）；**await 带 15s 超时**（asyncio.wait_for）防长任务取消挂起阻塞请求；反查失败直接跳过（expect_count 兜底）；**slash 命令不做 stop**（handler 正处于 agent run 内，stop=自杀）。fork 加停流是 v2.5.1 补的（实测发现：agent 回复中 fork，原 run 继续跑 → 分叉快照不确定 + 刷新后 SSE 断但后台还在跑）
- **存量 bug 修复**：http_rewind/http_fork/http_delete_message 补 `except HTTPException: raise`（v2.4.0 起 400/404 就被吞成 500）

### 轮次感知删除（v2.5.0）
- `http_delete_message` 用 `find_turn_user`/`find_turn_end`（**模块级函数，放 session_ops.py** 便于测试；plugin.py 因依赖 agentscope 无法在测试环境导入）：删 user 起点到下一条 user 前（含 system 工具链），替代旧版"相邻一对"

### 时区处理
会话文件 `created_at` 是无时区本地时间（Asia/Shanghai），前端可能是 UTC 或 Unix 秒数 → **统一转 Unix 秒数比较**，绕开时区转换。

### 多 agent 感知（v2.3.0）
- workspace 路径跟随当前 agent：`get_agent_for_request(request)` 解析（优先级：agent_id 参数 → request.state.agent_id → X-Agent-Id header → active agent）
- 前端 `callApi` 用**原生 fetch** + `host.getSelectedAgentId()` 手动设 `X-Agent-Id`；**禁用 `host.fetch`**（内部再拼一次 `/api` → `.../api/api/...` 404/405）

### 前端 purgeMessageCache（v2.5.8）
- rewind/delete 刷新前清：枚举 localStorage + sessionStorage 全部 key，凡 `qwenpaw_pending_user_msg_` 前缀一律删除（新版按多个 id 分别写，旧版双 key 清法会漏→reload 复活成假气泡）+ React 内存消息 store（root fiber 遍历 `clearSessionMessages` / `setMessages([])`，上限 8000 步）
- **不清** `qwenpaw_chat_input_draft_*`（输入框未发送草稿，localStorage 原生恢复）与 `qwenpaw_pending_new_chat`（新会话 composer armed 标志）
- fork/regen 刷新**不** purge（regen 走 HTTP API 发送后 reload，此时清缓存会干扰新 run 流式渲染）
- **已知副作用（作者确认接受，v2.6.0）**：全量清会连带清掉其他会话在途的
  `qwenpaw_pending_user_msg_*`；消息仍随 SSE 写入 session 文件、刷新可恢复，
  仅短暂影响在途气泡显示。不按 alias 精确清：宿主 id 为 `[agentId, sessionId]`
  或 `[realId, sessionId]`，realId（`getRealIdForSession`）未暴露给插件，
  精确清必漏 realId → 假气泡复活。

- 全部 best-effort（依赖宿主内部实现，QwenPaw 升级需复检）


### regen 发送契约与附件重建（v2.5.7~v2.6.5）
- **不用 DOM 模拟**：QwenPaw 2.3+ 前端已无 `qwenpaw-sender-input` / `qwenpaw-sender-actions-btn` 类名；regen 成功后直接 `POST /api/console/chat`（官方 SSE 接口，body=AgentRequest：session_id/user_id/channel/input[].content/stream），Bearer token + X-Agent-Id；`resp.ok` 必须显式检查（4xx 不 reject）
- **附件真实形态（QwenPaw 2.3.0.post1，真实会话取证）**：用户上传的附件**不**在 `metadata.qwenpaw_original_user_content`（旧版本才有），而是以 `type:data`(base64) 内联 content + 一句给模型的文本占位符「用户上传文件[ "名"]，已经下载到 C:\...\media\<uuid>_<name>」；英文形态 `User uploaded a file "x", downloaded to <path>`；旧 system-reminder 是 `file:///URL` 编码。原文件留在 media 目录，**不重新上传**
- **重建规则**（`session_ops.get_user_content` → `_rebuild_media_block`）：优先 metadata 原始块；否则从占位符提取已上传路径（正则覆盖中文带引号/英文/system-reminder，路径可含空格取到行尾），按扩展名分型重建，与宿主网页发送 `ri()` 一致：**图片=image(image_url)、视频=video(video_url)、音频=audio(data)、其余=file(file_url+file_name)**；图片必须是 image 块（宿主 file 分支 media_type 硬编码 octet-stream 模型看不到，image 分支才 mimetypes 猜 image/jpeg）；base64 data 块跳过不回灌；去重按归一化 URL（解码/去 file:///前导/统一分隔符）
- **身份不靠前端兜底**（v2.6.0+）：`window.currentUserId/currentChannel` 已废弃恒 default/console；`session_ops.resolve_identity()` 从宿主 ChatManager 的 ChatSpec 解析真实 (user_id, channel)（先带 user_id 过滤查隔离用户，查不到再不带过滤查一次纠正错兜底），全部 6 个 HTTP 端点统一调用并回传；前端 regen sendBody 用回传值，并补 `qwenpaw_client_message_id`（crypto.randomUUID）使宿主写 turn_state
- **纯文本兜底**：`rewound_content` 为空时退回 `[{type:text,text:rewound_message}]`



### fork 历史继承修复（v2.5.6）
- **根因**（2026-11-11 调查实锤）：scroll 簿记随会话文件持久化（`agent.scroll`，宿主
  manager `to_dict()`），fork 整文件复制后宿主 `_persist_new` 判定父历史「已持久化」
  （实际挂父 session_id）而全部跳过 → fork 会话在 history.db 零历史行。11 月的 fork
  全部中招；老 fork 有行系 session-sync 迁移期批量导入的孤例（`registered-sessions-v1`
  迁移 2026-11-10 17:42 完成后永久跳过扫描）。宿主官方 fork（`app/routers/fork.py`，
  spawn_subagent 用）同样只复制文件、不触碰 history.db，行为一致。
- **修复三步**（fork 时执行，`session_ops.fork()`）：
  1. 清持久化判定位（`SCROLL_PERSIST_KEYS` 7 键：persisted_ids/persisted_tcids/
     seq_by_tcid/seq_by_id/model_turn_seq/model_turn_nblk/leaf_by_id）→ 宿主以
     fork session_id 重新 write-through context；折叠状态位/synthetic_ids/index/
     continuation_summary 保留（语义正确）
  2. 库行复制（`_copy_history_rows`：单事务 `BEGIN IMMEDIATE` 原子 + `timeout=5` WAL
     busy 等待 + 幂等防御 fork_sid 已有行则跳过）→ 父会话全部行（**含已压缩驱逐、
     不在 context 里的历史**）挂 fork session_id，fork 后立即可查；FTS 同步补写，
     recall 工具行排除（对齐宿主 `_RECALL_TOOL_NAMES`）
  3. index 重映射（`_remap_scroll_index`）：驱逐索引 seq 按「旧→新」对照表（按
     dedup_key 配对）换成 fork 新编号 → 宿主 restore 重建内存索引、首次压缩重渲染
     目录卡片全部用 fork 自己的 seq，全程自洽；无映射的 seq（retention purge 过的）
     保留原值兜底
- **失败降级**：库复制失败（锁超时/表结构变化）→ 日志 WARNING + fork 照常完成
  （context 部分由 write-through 修复，被驱逐历史不可查）；不阻塞 fork 本身
- **schema 耦合**：依赖宿主 history.db 14 列 + external content FTS5；宿主大版本
  升级需复检。真库副本演练：1840 行复制 392ms、FTS 精确排除、幂等 ✓
  （`scripts/drill_real_db.py` 回归工具）
- **坑**：FTS external content 表 `SELECT rowid` 全扫描会回读主表——判断行是否
  在索引用 `fts_docsize`（宿主 history.py:504 同款）；unicode61 分词器不切中文
  token，MATCH 中文短语抽验不可靠

### Slash 命令
`register_slash_command()` 注册，返回 `Msg` 阻止 agent 继续，或返回 `None` 让 agent 继续处理。

### WebUI 按钮注册
- 用户消息（`chat.requestActions.add()`）：🔄 regen / ⏪ rewind / 🍴 fork
- 助手消息（`chat.actions.add()`）：🗑 delete / 🔄 regen / ⏪ rewind / 🍴 fork
- regen 两类气泡共用同一端点：用户气泡点按时后端从该用户消息位置往前找，
  命中的就是它自己，回灌其文本+完整附件（无需改后端）
- 探查按钮默认隐藏：`localStorage.setItem('SessionTools.debug', 'true')` 开启

## 版本要点
- **v2.6.5（2026-11-29）**：多路复审抽验后补全附件边界形态——英文提示
  `User uploaded a file "x", downloaded to`、中文带引号文件名、路径含空格、
  image(source.url) 重建、data(url) 与占位符去重归一化、扩展名集合对齐宿主
  （heic/avif/opus/amr 等）、regen 补 client_message_id 使 turn_state 写入。
  文档路过期描述（README 附件、docstring、测试命名）同步。测试 82 → 87。

- **v2.6.4（2026-11-29）**：网页发送 vs API 发送差异——宿主 `ri()` 按 MIME 分型
  （图片=`type:image`+image_url，视频/音频各有字段，其余=file）；v2.6.3 一律重建
  为 `type:file`，而宿主 file 分支 media_type 硬编码 octet-stream（模型认不出
  图像），image 分支才猜出 image/jpeg。改为按扩展名分型重建（image/video/audio/file），
  与网页发送一致；去重 key 覆盖各 URL 字段。测试仍 82。

- **v2.6.3（2026-11-29）**：真实会话（`ae9465d0-...`）取证推翻 v2.6.2 的附件
  修复——该版本附件以 `type:data`(base64) 内联 content + 文本占位符
  「已经下载到 C:\...\media\<uuid>_<name>」存在，**metadata 无原始块**；
  data 块被宿主 `_request_input_to_msgs`（无 data 分支）丢弃，附件一直丢。
  重写 `get_user_content`：从文本占位符提取已上传路径 → 重建
  `type:file`+`file_url`(本地路径)+`file_name`(去 uuid 前缀)，宿主
  `_ensure_url_scheme` 自动拼 `file://`，**无需重新上传**；撤销 v2.5.9 的
  `file_name→filename` 归一化（宿主读 file_name）。测试 79 → 82。

- **v2.6.2（2026-11-29）**：四路最终交叉复审 → 抽验后采纳两修：
  ① **H1 严重**：宿主把原始附件块存进 `metadata.qwenpaw_original_user_content`，
  `content` 里只剩 `<system-reminder>` 文本占位符；`get_user_content` 改为优先读
  metadata、回退 content，测试夹具改真实会话形态（附件此前实际一直丢失）。
  ② **M1**：`_resolve_identity` 从只用于 regen 扩展到全部 6 个 HTTP 端点。
  文档路三修（README 按钮表写反、前端注释过期、MEMORY 头部时间戳删除）。
  测试 78 → 79。复审 M2（无过滤回退歧义）/ L1（client_message_id）记录不改。

- **v2.6.1（2026-11-29）**：用户气泡新增 🔄 regen 按钮（`chat.requestActions.add()`），
  与助手气泡共用同一端点；用户气泡 `role="user"` 时后端从该位置往前找用户消息
  命中的就是自己，回灌文本+完整附件重新生成，无需改后端；confirm 文案改为
  两类气泡通用。纯前端 + 文档改动，测试仍 78。

- **v2.6.0（2026-11-29）**：M2 加固——前端 `window.currentUserId/currentChannel`
  已废弃恒兜底 default/console，不再依赖。新增 `session_ops.resolve_identity()`
  从宿主 ChatManager 的 ChatSpec 解析真实 `(user_id, channel)`（先带 user_id
  过滤查做用户隔离，查不到再不带过滤查一次纠正错兜底，未注册降级请求参数）；
  `http_regen` 解析后回传，前端 `POST /console/chat` 用回传值发送。测试 73 → 78。
  purge 全量清副作用经作者确认接受，详见「前端 purgeMessageCache」章节。

- **v2.5.9（2026-11-29）**：三路无上下文复审 → 逐条抽验后采纳两修：
  ① regen 发送检查 `resp.ok`（原先 fire-and-forget + `.catch` 只捕网络错误，
  401/409/400 会静默失败且用户消息已删）；② `get_user_content` 归一化
  `file_name` → `filename`（宿主 UI 上传写 `file_name`、schema 读 `filename`）。
  **驳回**：H1 的 token 来源错误子项（抽验确认宿主 `WFe()` 挂了 `getApiToken: go`）。
  **暂不改**：M2 `window.currentUserId` / `currentChannel` 恒兜底值——当前
  default/console 部署正确，宿主无更可靠身份 API，多 user 场景需复检。
  用例 72 → 73；README 版本同步；演练脚本硬编码用户名改 `Path.home()`。


- **v2.5.8（2026-11-29）**：purge 修复末尾残留假气泡——新版 QwenPaw 按多个 id
  （chat id / session id / realId）分别写 `qwenpaw_pending_user_msg_<id>`，旧版
  只清两个 id 会漏、reload 后复活成"不存在的气泡"；改为枚举两种 storage 全部
  key 按前缀全清。**草稿不碰**：`qwenpaw_chat_input_draft_*`（输入框未发送文本，
  localStorage 原生恢复）与 `qwenpaw_pending_new_chat`（新会话 pending composer
  armed 标志）前缀独立、明确不清。fiber 上限 4000 → 8000，去掉新版无效的
  `clearSessionMessages(undefined)`。纯前端改动。

- **v2.5.7（2026-11-29）**：regen 适配 QwenPaw 2.3+ —— 新版前端 bundle 已移除
  `qwenpaw-sender-input` / `qwenpaw-sender-actions-btn` 类名，旧 DOM 回填+模拟点击
  整体失效；改为成功后直接 `POST /api/console/chat`（官方 SSE 发送接口），
  绕开不稳定的聊天窗按钮定位。同时修复 regen 丢附件：`session_ops.get_user_content()`
  提取完整 content 块，后端 `rewound_content` 回传、前端原样回灌（附件沿用已上传
  media 路径，无需重传）。测试 65 → 72。

- **v2.5.6（2026-11-11）**：fork 历史继承修复——清 scroll 持久化判定位 7 键 + 库行复制（含已驱逐历史，单事务原子）+ index seq 重映射；fork 后新会话在 scroll 数据库立即可查父历史；**三子 agent 交叉复审**（A 核心/B 宿主对齐/C 测试文档）：B 10 项宿主假设全成立零发现；采纳 A-P2-1（remap 病态数据防御）+ C-P2×2（FTS 缺失降级/重复 dedup_key 降级真实路径覆盖，schema 对齐真库独立 ux_dedup）+ 日志区分（复制成功但重映射失败不误报）+ README 2.5.6 + drill 脚本 backup API；测试 52→65；真库演练 1840 行 392ms；作者实测两 fork 会话库行 16/16+26/26 全量重叠生效（详见「fork 历史继承修复」章节）
- **v2.5.5（2026-11-11）**：无上下文对抗复审（子 agent）修复——http_get_message 补 except ValueError→409（P2-1 半属实，regen 部分系复审误报驳回）；补 3 覆盖洞测试（role=""/naive completed_at/倒挂区间）；CHANGELOG 补 2.5.2 回退说明；README 安装示例版本同步
- **v2.5.4（2026-11-11）**：流式中刷新死区拦截（前端五按钮检测 created_at=0 直接提示等待，不发请求；该场景气泡无 original_id 且消息未持久化）
- **v2.5.3（2026-11-11）**：assistant 端区间定位（created_at ~ completed_at 自适应区间，数学依据=首段保存必然落在 [发送, 完成] 区间内；v2.5.2 曾尝试的同轮定位方案经作者确认数据后被此方案取代并回退）；user 端维持渐进窗口；completed_at 缺失显式报错；五端点+前端五按钮透传；右边界 +1s 容差防整秒截断缝隙
- **v2.5.1（2026-11-10）**：fork 也先停流（方案 B 补全，作者实测发现原会话未 stop）
- **v2.5.0（2026-11-10）**：反向吸收 qwenpaw-session-tools-pro（ccy-max 基于 v2.4.0 的 fork，只吸收 4 项：expect_count/删整轮/purgeMessageCache/思路）+ 自研 2 项（渐进窗口+role 定位、方案 B 主动停流）+ fork 走 ChatManager（移除手写 chats.json）；ChatSpec.created_at 有 default_factory 可省略；pro 未吸收项：快照/undo 系统、三层文本定位（原版有死函数 find_message_by_text_time_neighbors 未接线，仍保持未接线）、antd UI、regen 移除模拟点击
- **manifest 版本范围（2026-10-30 已修）**：`qwenpaw_version.max` 放宽至 **2.99.0**（排他上界，覆盖整个 2.x；官方恢复 max 检查后仍兼容）。详见小窝知识库《QwenPaw插件加载机制2.3.0b2.md》
- **v2.4.0**：original_id 精确匹配；`find_message_by_id()` 移除文本匹配残留；清理废弃文档
- **v2.3.0**：多 agent 感知 + host.fetch 陷阱修复
- **v2.2.0**：created_at 时区修复（LOCAL_TZ）、409/404 报错机制

## 测试

- `test_find_message.py`：87 用例（pytest + asyncio），覆盖定位（ISO/Unix/旧格式/时区）、assistant 区间匹配（漂移 8.8s 复现/截断缝隙/role 排除/上轮不误命中/缺失报错/naive completed_at/倒挂区间）、渐进窗口 3 层 + 闭区间边界（Δ=2.0/3.0）、role 筛选（含旧格式与显式 role=""）、多匹配报错、`find_turn_user`/`find_turn_end` 轮次辅助、边界；**v2.5.6 新增**：scroll 簿记继承修复（库行复制/FTS 排除/幂等/映射表、index 重映射、fork 端到端真临时 DB、降级路径含 FTS 缺失与重复 dedup_key 脏数据、old fmt 防御、index 病态结构防御）；跑法：`python -m pytest test_find_message.py -v`
- **2026-11-10 三子 agent 对抗复审**：报 2 P1 + 12 P2；P1（stop 长阻塞→加 15s 超时；三端点 HTTPException 被吞→补 raise）与关键 P2 全部采纳修复；驳回误报 1 条（ChatSpec.created_at 有 default_factory）；复审法沉淀：让复审员实测 `models.py` 可防"没查证就报必填缺失"类误报
- **2026-11-11 三子 agent 交叉复审（v2.5.6）**：分域 A 核心/B 宿主对齐/C 测试文档；B 10 项宿主假设全成立零发现；A 抓 remap 病态数据崩溃（P2），C 抓 README 版本引用过期（v2.5.5 的同步只改到 2.5.4 又没跟上）+「库坏降级」测试名不副实（db 不存在分支没进 try 块）；采纳前逐条抽验（grep 工具漏检 README 版本引用、读原文才实锤——抽验不能只信 grep）

## 参考

- 知识库：`memory/知识库/QwenPaw slash 命令机制.md`、`QwenPaw工具Schema生成机制.md`、`QwenPaw HTTP API 认证机制.md`、`QwenPaw源码聊天系统架构.md`（task_tracker/stop API）
