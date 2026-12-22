"""纯 UI / 命令 turn 删除与 Scroll 压缩摘要保留。"""
import json
from unittest.mock import patch

import pytest
from agentscope.state import AgentState

from session_ops import _truncate_state_fields, erase_and_rewind
from test_erase_core import _FakeConn, _FakeCursor, make_harness


class _PerTurnConn(_FakeConn):
    """按 turn_id 分派 transcript_messages 的 user 行（覆盖跨轮抹除场景）。"""

    def __init__(self, urow_by_tid, **kw):
        kw.setdefault("cid_turn_map", {"cid-0": "t0", "cid-1": "t1", "cid-2": "t2"})
        super().__init__(**kw)
        self.urow_by_tid = urow_by_tid

    def execute(self, sql, params=()):
        s = " ".join(sql.split())
        if ("FROM transcript_messages" in s and len(params) >= 2
                and "SELECT DISTINCT turn_id" not in s):
            self.events.append(s)
            return _FakeCursor(one=self.urow_by_tid.get(params[1]))
        return super().execute(sql, params)


async def _run(h, *, cid="", turn_id="", include_after=False):
    with patch(
        "qwenpaw.app.chats.projection_rebuild.rebuild_projections",
        side_effect=lambda conn: h["events"].append("REBUILD"),
    ):
        return await erase_and_rewind(
            h["catalog"], "sid", "u", "console",
            client_message_id=cid, turn_id=turn_id, include_after=include_after,
        )


class TestTruncateStateFieldsScrollSummary:
    def test_keeps_dict_continuation_summary_and_drops_stale_pointers(self):
        cs = {"text": "压缩摘要", "covered_seq": [1, 2, 3]}
        state = {"agent": {
            "scroll": {"continuation_summary": cs, "persisted_ids": ["old-1"],
                       "seq_by_id": {"old-1": [1, 1]}},
            "state": {
                "context": [{"role": "user", "name": "user",
                             "content": [{"type": "text", "text": "hi"}]}],
                "summary": "旧摘要",
                "middle_context": {"qwenpaw_auto_memory_turn_state": {"x": 1}, "keep": {"y": 2}},
                "reply_context": {"reply_id": "old-id", "cur_iter": 3},
            },
        }}
        out = _truncate_state_fields(state)
        assert out["agent"]["state"]["summary"] == "旧摘要"  # /compact 唯一完整摘要，必须保留
        assert out["agent"]["scroll"] == {"continuation_summary": cs}
        assert "qwenpaw_auto_memory_turn_state" not in out["agent"]["state"]["middle_context"]
        assert "reply_id" not in out["agent"]["state"]["reply_context"]
        # AgentState.model_validate 守门（防 reply_id=None 崩溃）
        loaded = AgentState.model_validate(out["agent"]["state"])
        assert isinstance(loaded.reply_id, str) and loaded.reply_id


class TestUiOnlyTurnErase:
    @pytest.mark.asyncio
    async def test_command_turn_deletes_transcript_only(self):
        """纯 UI / 命令 turn：删投影，不动 context / state_json。"""
        h = make_harness(
            urow_cid="cid-ui",
            blocks=[{"payload_json": json.dumps({"type": "text", "text": "/compact_str"})}],
        )
        res = await _run(h, cid="cid-ui")
        assert res["success"] is True, res["error"]
        assert res["erased_turns"] == ["t1"]
        assert res["rewound_text"] == "/compact_str"
        assert "REBUILD" in h["events"]
        assert "REPLACE" not in h["events"]  # 未触碰 state_json
        assert h["store"].replaced is None

    @pytest.mark.asyncio
    async def test_non_command_missing_cid_still_aborts(self):
        """真实对话轮 cid 不在 context 仍显式中止，不猜下标。"""
        h = make_harness(
            urow_cid="cid-gone",
            blocks=[{"payload_json": json.dumps({"type": "text", "text": "真实提问"})}],
        )
        res = await _run(h, cid="cid-gone")
        assert res["success"] is False
        assert "client id 缺失" in res["error"]
        assert not any(e.startswith("DELETE") for e in h["events"])

    @pytest.mark.asyncio
    async def test_slash_text_with_cid_in_context_uses_normal_erase(self):
        """/ 开头但 cid 确实在 context 中时，仍走正常 context 截断。"""
        h = make_harness(urow_cid="cid-1",
                         blocks=[{"payload_json": json.dumps({"type": "text", "text": "/compact"})}])
        res = await _run(h, cid="cid-1", include_after=True)
        assert res["success"] is True
        assert "REPLACE" in h["events"]
        assert h["store"].replaced is not None

    @pytest.mark.asyncio
    async def test_command_rewind_with_later_real_turns_truncates_context(self):
        """BLOCKER 回归：命令 turn 起点 include_after=True、后续有真实轮必须真截断。"""
        h = make_harness(
            urow_cid="cid-ui",
            blocks=[{"payload_json": json.dumps({"type": "text", "text": "/compact"})}],
        )
        base = h["conn"]
        h["store"]._conn = _PerTurnConn(
            {"t1": {"message_id": "m-ui", "client_message_id": "cid-ui"},
             "t2": {"message_id": "m-2", "client_message_id": "cid-2"}},
            running=base.running, turns=base.turns, urow=base.urow,
            blocks=base.blocks, srow=base.srow, after=base.after, events=h["events"],
        )
        res = await _run(h, cid="cid-ui", include_after=True)
        assert res["success"] is True, res["error"]
        assert res["erased_turns"] == ["t1", "t2"]
        assert "REPLACE" in h["events"]  # 未跳过 step10
        assert h["store"].replaced["state"]["agent"]["state"]["context"] == h["ctx"][:4]

    @pytest.mark.asyncio
    async def test_none_cid_slash_text_does_not_bypass_context(self):
        """cid 为 None 时不得以 / 前缀绕过 context 截断判据。"""
        h = make_harness(
            urow_cid=None,
            blocks=[{"payload_json": json.dumps({"type": "text", "text": "/foo"})}],
        )
        res = await _run(h, cid="cid-1")
        assert res["success"] is False
        assert "client id 缺失" in res["error"]
        assert not any(e.startswith("DELETE") for e in h["events"])

    @pytest.mark.asyncio
    async def test_first_str_text_block_used_for_slash_detection(self):
        """判据取首条 str text block，不被 None/多块拼接污染。"""
        h = make_harness(
            urow_cid="cid-ui",
            blocks=[
                {"payload_json": json.dumps({"type": "text", "text": None})},
                {"payload_json": json.dumps({"type": "text", "text": "/compact"})},
            ],
        )
        res = await _run(h, cid="cid-ui")
        assert res["success"] is True, res["error"]
        assert "REPLACE" not in h["events"]
        assert any("DELETE FROM event_log" in e for e in h["events"])


    @pytest.mark.asyncio
    async def test_command_rewind_with_no_context_hits_skips_state(self):
        """纯展示条目 rewind/regen：范围无真实轮命中 context 时只抹投影，不动 state。"""
        h = make_harness(
            urow_cid="cid-ui",
            blocks=[{"payload_json": json.dumps({"type": "text", "text": "/history"})}],
        )
        base = h["conn"]
        h["store"]._conn = _PerTurnConn(
            {"t1": {"message_id": "m-ui", "client_message_id": "cid-ui"},
             "t2": {"message_id": "m-ui2", "client_message_id": "cid-ui2"}},
            running=base.running, turns=base.turns, urow=base.urow,
            blocks=base.blocks, srow=base.srow, after=base.after, events=h["events"],
        )
        res = await _run(h, cid="cid-ui", include_after=True)
        assert res["success"] is True, res["error"]
        assert res["erased_turns"] == ["t1", "t2"]
        assert res["rewound_text"] == "/history"
        assert "REBUILD" in h["events"]
        assert "REPLACE" not in h["events"]
        assert h["store"].replaced is None

    @pytest.mark.asyncio
    async def test_real_turn_rewind_with_no_context_hits_still_aborts(self):
        """非 / 开头真实轮在范围无 context 命中时仍显式中止，禁止静默兜底。"""
        h = make_harness(
            urow_cid="cid-gone",
            blocks=[{"payload_json": json.dumps({"type": "text", "text": "真实提问"})}],
        )
        base = h["conn"]
        h["store"]._conn = _PerTurnConn(
            {"t1": {"message_id": "m-1", "client_message_id": "cid-gone"},
             "t2": {"message_id": "m-2", "client_message_id": "cid-gone2"}},
            running=base.running, turns=base.turns, urow=base.urow,
            blocks=base.blocks, srow=base.srow, after=base.after, events=h["events"],
        )
        res = await _run(h, cid="cid-gone", include_after=True)
        assert res["success"] is False
        assert "client id 缺失" in res["error"]
        assert not any(e.startswith("DELETE") for e in h["events"])
