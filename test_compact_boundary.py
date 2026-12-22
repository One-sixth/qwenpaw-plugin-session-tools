"""压缩边界显式护栏：禁止回退/删除已被压缩摘出 context 的历史 turn。"""
import json
from unittest.mock import patch

import pytest

from session_ops import _context_window_min_seq, erase_and_rewind
from test_erase_core import _FakeCursor, make_harness


async def _run(h, *, cid="", turn_id="", include_after=True):
    with patch(
        "qwenpaw.app.chats.projection_rebuild.rebuild_projections",
        side_effect=lambda conn: h["events"].append("REBUILD"),
    ):
        return await erase_and_rewind(
            h["catalog"], "sid", "u", "console",
            client_message_id=cid, turn_id=turn_id, include_after=include_after,
        )


class TestContextWindowMinSeq:
    def test_per_cid_latest_then_min_across_cids(self):
        """同 cid 多 turn（regenerate 复用 cid）取最新，再跨 cid 取最小。"""
        rows = {"cid-a": ["t1", "t3"], "cid-b": ["t2"]}

        class _C:
            def execute(self, sql, params=()):
                return _FakeCursor(all_rows=[{"turn_id": t} for t in rows[params[1]]])

        seq = {"t1": 1, "t2": 2, "t3": 3}
        # cid-a 取 max=3、cid-b=2 → 跨 cid min=2；若同 cid 取 min 会得 1（越界放宽）
        assert _context_window_min_seq(_C(), "sid", {"cid-a": 0, "cid-b": 2}, seq) == 2

    def test_returns_none_when_no_cid_maps_to_turn(self):
        class _C:
            def execute(self, sql, params=()):
                return _FakeCursor(all_rows=[])

        assert _context_window_min_seq(_C(), "sid", {"cid-a": 0}, {"t1": 1}) is None


class TestCompactBoundaryGuard:
    @pytest.mark.parametrize("include_after", [True, False])
    @pytest.mark.asyncio
    async def test_command_turn_before_boundary_aborts_with_zero_delete(self, include_after):
        """压缩前的旧 /compact 气泡不得绕过纯展示分支回退或删除。"""
        h = make_harness(
            urow_cid="cid-ui",
            blocks=[{"payload_json": json.dumps({"type": "text", "text": "/compact"})}],
            cid_turn_map={"cid-0": "t2", "cid-1": "t2", "cid-2": "t2"},
        )
        res = await _run(h, cid="cid-ui", include_after=include_after)
        assert res["success"] is False
        assert "压缩边界之前" in res["error"]
        assert not any(e.startswith("DELETE") for e in h["events"])
        assert "REBUILD" not in h["events"]
        assert h["store"].replaced is None

    @pytest.mark.asyncio
    async def test_real_turn_before_boundary_aborts(self):
        h = make_harness(
            urow_cid="cid-gone",
            blocks=[{"payload_json": json.dumps({"type": "text", "text": "真实提问"})}],
            cid_turn_map={"cid-0": "t2", "cid-1": "t2", "cid-2": "t2"},
        )
        res = await _run(h, cid="cid-gone", include_after=True)
        assert res["success"] is False
        assert "压缩边界之前" in res["error"]
        assert not any(e.startswith("DELETE") for e in h["events"])

    @pytest.mark.asyncio
    async def test_undeterminable_boundary_aborts(self):
        h = make_harness(
            urow_cid="cid-ui",
            blocks=[{"payload_json": json.dumps({"type": "text", "text": "/history"})}],
            cid_turn_map={},
        )
        res = await _run(h, cid="cid-ui", include_after=True)
        assert res["success"] is False
        assert "无法确定当前上下文压缩边界" in res["error"]
        assert not any(e.startswith("DELETE") for e in h["events"])

    @pytest.mark.asyncio
    async def test_turn_at_boundary_is_allowed(self):
        """target_seq == ctx_min_seq 属当前窗口内，不得误拦。"""
        h = make_harness(
            urow_cid="cid-ui",
            blocks=[{"payload_json": json.dumps({"type": "text", "text": "/compact_str"})}],
            cid_turn_map={"cid-0": "t1", "cid-1": "t1", "cid-2": "t2"},
        )
        res = await _run(h, cid="cid-ui", include_after=True)
        assert res["success"] is True, res["error"]
        assert res["erased_turns"] == ["t1", "t2"]
