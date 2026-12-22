"""legacy 老会话消息定位：step1 turn_id 兜底 + 4 端点契约。"""
import asyncio
import importlib.util
import inspect
import sys
import types
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

import session_ops
from session_ops import erase_and_rewind
from test_erase_core import make_harness

# plugin.py 用相对导入 from .session_ops，按虚拟包名加载以复用同一 session_ops 模块
_ROOT = Path(__file__).parent
_PKG = "session_tools_test_pkg"
if _PKG not in sys.modules:
    _pkg = types.ModuleType(_PKG)
    _pkg.__path__ = [str(_ROOT)]
    sys.modules[_PKG] = _pkg
    sys.modules[f"{_PKG}.session_ops"] = session_ops
    _spec = importlib.util.spec_from_file_location(f"{_PKG}.plugin", _ROOT / "plugin.py")
    plugin = importlib.util.module_from_spec(_spec)
    sys.modules[f"{_PKG}.plugin"] = plugin
    _spec.loader.exec_module(plugin)
else:
    plugin = sys.modules[f"{_PKG}.plugin"]


async def _run_turn_id(h, *, turn_id, cid="", include_after=True):
    with patch(
        "qwenpaw.app.chats.projection_rebuild.rebuild_projections",
        side_effect=lambda conn: h["events"].append("REBUILD"),
    ):
        return await erase_and_rewind(
            h["catalog"], "sid", "u", "console",
            client_message_id=cid, turn_id=turn_id, include_after=include_after,
        )


class TestEraseTurnIdLocator:
    @pytest.mark.asyncio
    async def test_turn_id_only_rewind(self):
        """仅 turn_id：跳过 find_turn_for_message，复用 seq_by_turn 定存在。"""
        h = make_harness()
        res = await _run_turn_id(h, turn_id="t1", include_after=True)
        assert res["success"] is True
        assert res["erased_turns"] == ["t1", "t2"]
        assert h["store"].find_calls == []

    @pytest.mark.asyncio
    async def test_turn_id_only_delete(self):
        h = make_harness()
        res = await _run_turn_id(h, turn_id="t1", include_after=False)
        assert res["success"] is True
        assert res["erased_turns"] == ["t1"]

    @pytest.mark.asyncio
    async def test_nonexistent_turn_id_aborts_before_delete(self):
        h = make_harness()
        res = await _run_turn_id(h, turn_id="t99")
        assert res["success"] is False
        assert "不在 transcript_turns 中" in res["error"]
        assert not any(e.startswith("DELETE") for e in h["events"])

    @pytest.mark.asyncio
    async def test_running_guard_still_first_in_transaction(self):
        h = make_harness(running=1)
        res = await _run_turn_id(h, turn_id="t1")
        assert res["success"] is False
        assert "未完成的回合" in res["error"]
        assert not any(e.startswith("DELETE") for e in h["events"])

    @pytest.mark.asyncio
    async def test_two_keys_same_turn_passes(self):
        h = make_harness()  # find_turn_for_message → "t1"
        res = await _run_turn_id(h, turn_id="t1", cid="cid-1")
        assert res["success"] is True
        assert h["store"].find_calls == [{"session_id": "sid", "client_message_id": "cid-1"}]

    @pytest.mark.asyncio
    async def test_two_keys_different_turn_aborts(self):
        h = make_harness()
        h["store"].target_turn = "t2"
        res = await _run_turn_id(h, turn_id="t1", cid="cid-1")
        assert res["success"] is False
        assert "指向不同回合" in res["error"]
        assert not any(e.startswith("DELETE") for e in h["events"])

    @pytest.mark.asyncio
    async def test_two_keys_regenerate_prefix_no_false_conflict(self):
        """宿主 regenerate:<cid>:<uuid> 形态的 turn_id 与 cid 同指一轮，不误报。"""
        regen_turn = "regenerate:cid-1:abc123"
        h = make_harness(turns=[{"turn_id": "t0", "turn_seq": 0},
                                {"turn_id": regen_turn, "turn_seq": 1}])
        h["store"].target_turn = regen_turn
        res = await _run_turn_id(h, turn_id=regen_turn, cid="cid-1")
        assert res["success"] is True


    @pytest.mark.asyncio
    async def test_blank_turn_id_treated_as_absent(self):
        """纯空白 turn_id 视为未提供，不误报 409。"""
        h = make_harness()
        res = await _run_turn_id(h, turn_id="   \t ", cid="cid-1")
        assert res["success"] is True
        assert h["store"].find_calls == [
            {"session_id": "sid", "message_id": None, "client_message_id": "cid-1"}
        ]

    @pytest.mark.asyncio
    async def test_client_prefix_cid_normalized(self):
        """cid 带 client: 前缀时剥取，与消息内 cid 处理对称。"""
        h = make_harness()
        res = await _run_turn_id(h, turn_id="t1", cid="client:cid-1")
        assert res["success"] is True
        assert h["store"].find_calls == [{"session_id": "sid", "client_message_id": "cid-1"}]


class TestEndpointsTurnIdContract:
    def _req(self):
        return MagicMock()

    def test_all_four_endpoints_accept_turn_id(self):
        for fn in (plugin.http_rewind, plugin.http_regen,
                   plugin.http_delete_message, plugin.http_get_message):
            assert "turn_id" in inspect.signature(fn).parameters
        assert "regen_client_id" in inspect.signature(plugin.http_regen).parameters

    @pytest.mark.parametrize("fn,kwargs", [
        (plugin.http_rewind, {"client_message_id": "", "turn_id": ""}),
        (plugin.http_regen, {"regen_client_id": "", "turn_id": ""}),
        (plugin.http_delete_message, {"client_message_id": "", "turn_id": ""}),
        (plugin.http_get_message, {"client_message_id": "", "turn_id": ""}),
    ])
    def test_empty_locator_returns_400(self, fn, kwargs):
        with pytest.raises(HTTPException) as ei:
            asyncio.run(fn(self._req(), "sid", user_id="u", channel="console", **kwargs))
        assert ei.value.status_code == 400

    def test_regen_turn_id_only_passthrough(self):
        fake = AsyncMock(return_value={
            "success": True, "erased_turns": ["legacy:11"],
            "rewound_text": "hello", "rewound_content": [{"type": "text", "text": "hello"}],
        })
        with patch.object(plugin, "_resolve_identity", AsyncMock(return_value=("u", "console"))), \
             patch.object(plugin, "_stop_session_stream", AsyncMock()), \
             patch.object(plugin, "_get_workspace", AsyncMock(return_value=MagicMock())), \
             patch.object(plugin, "erase_and_rewind", fake):
            res = asyncio.run(plugin.http_regen(
                self._req(), "sid", user_id="u", channel="console",
                regen_client_id="", turn_id="legacy:11",
            ))
        assert res["success"] is True
        kw = fake.call_args.kwargs
        assert kw["client_message_id"] == "" and kw["turn_id"] == "legacy:11"

    def test_get_message_turn_id_only_passthrough(self):
        fake = MagicMock(return_value=(0, {"id": "u11"}))
        with patch.object(plugin, "_resolve_identity", AsyncMock(return_value=("u", "console"))), \
             patch.object(plugin, "_get_workspace", AsyncMock(return_value=MagicMock())), \
             patch.object(plugin, "get_message_from_transcript", fake):
            res = asyncio.run(plugin.http_get_message(
                self._req(), "sid", user_id="u", channel="console",
                client_message_id="", turn_id="legacy:11",
            ))
        assert res["message"] == {"id": "u11"}
        assert fake.call_args.kwargs == {"client_message_id": "", "turn_id": "legacy:11"}


    def test_blank_query_strings_return_400(self):
        """端点层空白定位参数视为未提供 → 400。"""
        with pytest.raises(HTTPException) as ei:
            asyncio.run(plugin.http_get_message(
                self._req(), "sid", user_id="u", channel="console",
                client_message_id="  ", turn_id=" \t ",
            ))
        assert ei.value.status_code == 400

