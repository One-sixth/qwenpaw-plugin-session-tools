"""抹除内核（erase_and_rewind）成功路径单测 + helper 边界分支。

此前内核事务块（session_ops.py:1021-1163）零单测，注释称"核心 SQL 由副本
实验脚本取证"——但脚本已删，属回归盲区。本文件用假 conn/store 覆盖：
- regen/rewind 截断到目标之前；delete 只挖目标单轮、保留后续轮
- client id 反向末匹配；running 自锁；找不到 client id 显式报错
- SQL 删 FK / 删 event / rebuild / replace 顺序 + 截断后用 rebuild 后现值
- state 字段清理副作用（summary/scroll/reply_id/auto_memory）
不依赖真实 DB / qwenpaw 宿主，rebuild_projections 走 patch。

运行：pytest test_erase_core.py -q
"""

import json
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import pytest

from session_ops import (
    CLIENT_ID_KEY,
    _clean_content_blocks,
    _message_to_dict,
    _truncate_state_fields,
    erase_and_rewind,
    get_message_from_transcript,
)


class _FakeCursor:
    def __init__(self, one=None, all_rows=None):
        self._one = one
        self._all = all_rows or []

    def fetchone(self):
        return self._one

    def fetchall(self):
        return self._all


class _FakeConn:
    """按 SQL 特征分派结果，并记录执行序列供顺序断言。"""

    def __init__(self, *, running, turns, urow, blocks, srow, after, events,
                 cid_turn_map=None):
        self.running = running
        self.turns = turns
        self.urow = urow
        self.blocks = blocks
        self.srow = srow
        self.after = after
        self.events = events
        self.cid_turn_map = cid_turn_map if cid_turn_map is not None else {}

    def execute(self, sql, params=()):
        s = " ".join(sql.split())
        self.events.append(s)
        if "SELECT count(*)" in s and "event_log" in s:
            return _FakeCursor(one=[self.running])
        if "FROM transcript_turns" in s:
            return _FakeCursor(all_rows=self.turns)
        if "FROM transcript_messages" in s:
            if "SELECT DISTINCT turn_id" in s and len(params) >= 2:
                tid = self.cid_turn_map.get(params[1])
                return _FakeCursor(all_rows=[{"turn_id": tid}] if tid else [])
            return _FakeCursor(one=self.urow)
        if "FROM transcript_blocks" in s:
            return _FakeCursor(all_rows=self.blocks)
        if s.startswith("SELECT state_json"):
            return _FakeCursor(one=self.srow)
        if s.startswith("SELECT context_generation"):
            return _FakeCursor(one=self.after)
        return _FakeCursor()


class _FakeStore:
    def __init__(self, conn, target_turn, events):
        self._conn = conn
        self.target_turn = target_turn
        self.events = events
        self.replaced = None
        self.find_calls = []

    def find_turn_for_message(self, **kw):
        self.find_calls.append(kw)
        return self.target_turn

    @contextmanager
    def _transaction(self):
        yield

    def replace_runtime_state(self, **kw):
        self.events.append("REPLACE")
        self.replaced = kw


class _FakeHandle:
    def __init__(self, store):
        self.store = store


class _FakeCatalog:
    def __init__(self, handle):
        self._handle = handle

        @contextmanager
        def lease(**kw):
            yield self._handle

        self._lease = lease


def _base_ctx():
    def u(cid):
        return {"role": "user", "metadata": {CLIENT_ID_KEY: cid},
                "content": [{"type": "text", "text": "u"}]}
    def a():
        return {"role": "assistant", "content": [{"type": "text", "text": "a"}]}
    return [u("cid-0"), a(), u("cid-1"), a(), u("cid-2"), a()]


def _base_state(ctx):
    return {"agent": {
        "state": {
            "context": ctx,
            "summary": "old summary",
            "reply_context": {"reply_id": "old-id", "cur_iter": 3},
            "middle_context": {
                "qwenpaw_auto_memory_turn_state": {"x": 1},
                "keep": {"y": 2},
            },
        },
        "scroll": {"continuation_summary": "old"},
    }}


def _base_turns():
    return [
        {"turn_id": "t0", "turn_seq": 0},
        {"turn_id": "t1", "turn_seq": 1},
        {"turn_id": "t2", "turn_seq": 2},
    ]


def make_harness(*, ctx=None, turns=None, target_turn="t1", urow_cid="cid-1",
                 urow_mid="m1", blocks=None, running=0, state_missing=False,
                 after=None, cid_turn_map=None):
    ctx = ctx if ctx is not None else _base_ctx()
    turns = turns if turns is not None else _base_turns()
    state = _base_state(ctx)
    events = []
    srow = None if state_missing else {
        "state_json": json.dumps(state),
        "context_generation": "5",
        "current_usage_json": None,
    }
    after = after if after is not None else {
        "context_generation": "9",
        "current_usage_json": json.dumps({"input_tokens": 7}),
    }
    conn = _FakeConn(
        running=running, turns=turns,
        urow={"message_id": urow_mid, "client_message_id": urow_cid},
        blocks=blocks if blocks is not None else [
            {"payload_json": json.dumps({"type": "text", "text": "orig"})}
        ],
        srow=srow, after=after, events=events,
        cid_turn_map=(cid_turn_map if cid_turn_map is not None
                      else {"cid-0": "t0", "cid-1": "t1", "cid-2": "t2"}),
    )
    store = _FakeStore(conn, target_turn, events)
    catalog = _FakeCatalog(_FakeHandle(store))
    return {"catalog": catalog, "conn": conn, "store": store,
            "events": events, "state": state, "ctx": ctx}


async def run_erase(h, *, message_id="m-target", client_message_id="", include_after=True):
    with patch(
        "qwenpaw.app.chats.projection_rebuild.rebuild_projections",
        side_effect=lambda conn: h["events"].append("REBUILD"),
    ):
        return await erase_and_rewind(
            h["catalog"], "sid", "u", "console",
            message_id=message_id, client_message_id=client_message_id,
            include_after=include_after,
        )


class TestEraseSuccessPaths:
    @pytest.mark.asyncio
    async def test_regen_truncates_and_cleans_state(self):
        h = make_harness()
        res = await run_erase(h, include_after=True)
        assert res["success"] is True
        assert res["erased_turns"] == ["t1", "t2"]
        assert res["rewound_text"] == "orig"
        assert res["error"] is None
        assert h["store"].find_calls[-1]["message_id"] == "m-target"

        replaced = h["store"].replaced
        assert replaced is not None
        inner = replaced["state"]["agent"]["state"]
        assert inner["context"] == h["ctx"][:2]  # 截到目标 U1 之前
        assert inner["summary"] == "old summary"  # /compact 唯一完整摘要，必须保留
        assert "reply_id" not in inner["reply_context"]
        assert "scroll" not in replaced["state"]["agent"]
        assert "qwenpaw_auto_memory_turn_state" not in inner["middle_context"]
        assert inner["middle_context"]["keep"] == {"y": 2}  # 非陈旧字段保留

        # generation/usage 用 rebuild 后现值（9 / {input_tokens:7}），非旧快照 5/None
        assert replaced["context_generation"] == 9
        assert replaced["current_usage"] == {"input_tokens": 7}

    @pytest.mark.asyncio
    async def test_pure_client_id_locates_and_erases(self):
        """只传 client_message_id（message_id 为空）也能定位 turn 并完成抹除。"""
        h = make_harness()
        res = await run_erase(h, message_id="", client_message_id="f7ede328-live-cid")
        assert res["success"] is True
        assert res["erased_turns"] == ["t1", "t2"]
        # 断言 client id 原样透传给宿主 find_turn_for_message
        call = h["store"].find_calls[-1]
        assert call["client_message_id"] == "f7ede328-live-cid"
        assert call["message_id"] is None  # 空串被归一为 None
        # 抹除后 context 真截断
        inner = h["store"].replaced["state"]["agent"]["state"]
        assert inner["context"] == h["ctx"][:2]

    @pytest.mark.asyncio
    async def test_operation_order_fk_event_rebuild_replace(self):
        h = make_harness()
        await run_erase(h, include_after=True)
        ev = h["events"]
        i_fk = next(i for i, e in enumerate(ev) if "DELETE FROM projection_turn_usage" in e)
        i_log = next(i for i, e in enumerate(ev) if "DELETE FROM event_log" in e)
        i_rebuild = ev.index("REBUILD")
        i_replace = ev.index("REPLACE")
        assert i_fk < i_log < i_rebuild < i_replace

    @pytest.mark.asyncio
    async def test_delete_middle_turn_keeps_later_turns(self):
        h = make_harness()
        res = await run_erase(h, include_after=False)
        assert res["success"] is True
        assert res["erased_turns"] == ["t1"]  # 只挖目标单轮
        inner = h["store"].replaced["state"]["agent"]["state"]
        assert inner["context"] == [h["ctx"][0], h["ctx"][1], h["ctx"][4], h["ctx"][5]]

    @pytest.mark.asyncio
    async def test_delete_last_turn_equals_truncate(self):
        h = make_harness(target_turn="t2", urow_cid="cid-2")
        res = await run_erase(h, include_after=False)
        assert res["erased_turns"] == ["t2"]
        inner = h["store"].replaced["state"]["agent"]["state"]
        assert inner["context"] == h["ctx"][:4]

    @pytest.mark.asyncio
    async def test_client_id_reverse_last_match(self):
        ctx = _base_ctx()
        ctx[4]["metadata"][CLIENT_ID_KEY] = "cid-1"  # 重复 client id
        h = make_harness(ctx=ctx)
        await run_erase(h, include_after=True)
        inner = h["store"].replaced["state"]["agent"]["state"]
        assert inner["context"] == ctx[:4]  # 截在最后一次出现（idx4），不多删

    @pytest.mark.asyncio
    async def test_rewound_content_cleaned_from_transcript(self):
        blocks = [{"payload_json": json.dumps(
            {"type": "text", "text": "原", "delta": False, "msg_id": "x"},
        )}]
        h = make_harness(blocks=blocks)
        res = await run_erase(h)
        assert res["rewound_text"] == "原"
        assert res["rewound_content"] == [{"type": "text", "text": "原"}]


class TestEraseGuardPaths:
    @pytest.mark.asyncio
    async def test_running_turn_blocks_and_does_no_delete(self):
        h = make_harness(running=1)
        res = await run_erase(h)
        assert res["success"] is False
        assert "未完成的回合" in res["error"]
        assert not any("DELETE" in e for e in h["events"])
        assert h["store"].replaced is None

    @pytest.mark.asyncio
    async def test_missing_client_id_fails_loud(self):
        h = make_harness(urow_cid="cid-not-in-context")
        res = await run_erase(h)
        assert res["success"] is False
        assert "client id" in res["error"]
        assert not any("DELETE" in e for e in h["events"])
        assert h["store"].replaced is None

    @pytest.mark.asyncio
    async def test_target_turn_not_in_turns(self):
        h = make_harness(target_turn="tX")
        res = await run_erase(h)
        assert res["success"] is False
        assert "不在 transcript_turns" in res["error"]

    @pytest.mark.asyncio
    async def test_session_runtime_missing(self):
        h = make_harness(state_missing=True)
        res = await run_erase(h)
        assert res["success"] is False
        assert "session_runtime" in res["error"]

    @pytest.mark.asyncio
    async def test_handle_without_store(self):
        h = make_harness()
        h["catalog"]._handle.store = None
        res = await run_erase(h)
        assert res["success"] is False
        assert "store" in res["error"]

    @pytest.mark.asyncio
    async def test_empty_erase_range(self):
        # include_after=True 时所有目标及之后的 turn 都是 mask: → 抹除范围为空
        turns = [{"turn_id": "mask:t0", "turn_seq": 0}]
        h = make_harness(turns=turns, target_turn="mask:t0")
        res = await run_erase(h, include_after=True)
        assert res["success"] is False
        assert "抹除范围为空" in res["error"]
        assert not any("DELETE" in e for e in h["events"])

    @pytest.mark.asyncio
    async def test_bad_payload_json_falls_back_to_text(self):
        # payload_json 不是合法 JSON → 回退为纯文本块，不抛异常
        h = make_harness(blocks=[{"payload_json": "plain text block"}])
        res = await run_erase(h)
        assert res["success"] is True
        assert res["rewound_text"] == "plain text block"


class TestHelperEdges:
    def test_truncate_state_fields_malformed_raises(self):
        with pytest.raises(ValueError, match="结构异常"):
            _truncate_state_fields({"agent": "not-a-dict"})

    def test_clean_content_blocks_model_dump_object(self):
        class Obj:
            def model_dump(self, mode):
                return {"type": "text", "text": "from-obj", "junk": 1}

        assert _clean_content_blocks([Obj()]) == [{"type": "text", "text": "from-obj"}]

    def test_get_message_from_transcript_no_cursor_stops(self):
        m = MagicMock()
        m.id = "other"
        m.metadata = {}
        page = MagicMock(messages=[m], has_more=True, next_before=None)
        cat = MagicMock()
        cat.get_page.return_value = page
        assert get_message_from_transcript(
            cat, "sid", "u", "c", client_message_id="target-cid",
        ) == (None, None)
        assert cat.get_page.call_count == 1  # 无游标时立即终止，不空转

    def test_message_to_dict_fallback(self):
        class Bad:
            id = "mid"
            role = "user"
            content = [{"type": "text", "text": "x"}]
            metadata = {"a": 1}

            def model_dump(self, mode):
                raise RuntimeError("boom")

        assert _message_to_dict(Bad()) == {
            "id": "mid", "role": "user",
            "content": [{"type": "text", "text": "x"}], "metadata": {"a": 1},
        }
