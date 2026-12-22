# 改进方案：纯展示条目支持 rewind 与 regen

## 痛点
作者真机确认 2.12.4 中 `/compact`、`/compact_str`、`/history` 等纯 UI 命令气泡的「🗑 删除」已能正确物理抹除，但「⏪ 回退」与「🔄 重新生成」在这些条目上仍报「无法在模型 context 中定位目标 user 消息（client id 缺失）」并中止、零删除。

## 根因
`session_ops.py:erase_and_rewind` step6 按 `include_after` 分两条路径：
- delete（`include_after=False`）单轮分支已识别纯 UI / 命令 turn（`target_cid` 非空、不在 context、目标 user 首条 text block 以 `/` 开头），只删 event + rebuild，跳过 context 截断与 `replace_runtime_state`。
- rewind/regen（`include_after=True`）范围分支对 `erase_turns` 中所有真实轮 cid 与 context 求交：只要命中任一真实轮即真截断；若命中为空（典型如 `/compact_str`、`/history` 位于会话末尾，其后没有真实对话轮留在 context），落到 step6 末尾「找不到 client id → 显式中止」，把「本来无需回退任何真实轮」误判成「定位失败」。

以 fork 会话 `40c949e4-9682-410c-8b5d-7d6be5c80609` 实测为例：context 8 条中的真实轮为 `01286576`、`e21953d6`、`c70f0117`（turn 10/12/13），末尾三个 `/compact`(11)、`/compact_str`(14)、`/history`(16) 全是纯展示命令，从 `/compact_str` 或 `/history` 起点抹除时 `hits` 必为空。

## 作者裁定
- 抹除范围：按 rewind 原语义，抹除目标及之后所有 turn；**仅当抹除范围内没有任何真实轮命中 context 时**，才允许跳过 context 截断，只删 event + rebuild。范围内有任一真实轮命中 context，仍强制真截断（保留两路复审 BLOCKER 的护栏）。
- regen 成功后：按 regen 原语义重发目标命令原文，即重新执行一次 `/compact_str` 或 `/history`；前端现有重发逻辑不动。

## 改动范围
仅 `session_ops.py` step6 一处：把纯展示判据 `is_command_turn` 提到 `include_after` 分支之前统一计算，两分支共享；`include_after=True` 在 `hits` 为空时令 `ui_only_turn = is_command_turn`。step1~5、step7~10、step4/5 与事务顺序铁律不变；`plugin.py` 与前端 `index.js` 零改动。

## 边界与护栏
- `hits` 非空 ⇒ 必定真截断，绝不走 `ui_only_turn`（防「event 删了、context 留着被抹真实轮」）。
- 目标非 `/` 开头、或 `target_cid` 为空、或 `target_cid` 仍在 context ⇒ `is_command_turn=False`；`hits` 为空时仍按原规则显式报错中止，不猜下标、不静默兜底。
- `ui_only_turn=True` 时跳过 step10（不改 `state_json`、不调 `replace_runtime_state`），双摘要与 context 原样保留。

## 回归清单
- 单测：纯展示条目 `include_after=True` 且 `hits` 为空 → 成功、`ui_only_turn=True`、跳过 `replace_runtime_state`；`hits` 非空 → 真截断；非 `/` 开头且 `hits` 为空 → 显式中止。
- 真实副本三场景：`/history` 起点 rewind/regen、`/compact_str` 起点 rewind/regen、`/compact` 起点 rewind（含后续真实轮，必须真截断且双摘要保留）。
- 隐私扫描全 0；旧测试全绿。
