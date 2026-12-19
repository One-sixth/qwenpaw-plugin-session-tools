"""slash regen 后台两段式（_regen_stage2）单测。

覆盖：idle 轮询 → 抹除 → 全新 cid 新请求 → 失败 send_text 兜底。
用 patch 协作者 + 真函数体，断言真不变量（cid 变化、request_context 干净、
send_text 被 await），避免"没抛异常即过"的假绿。

运行：pytest test_regen_stage2.py -q
"""
import asyncio
import importlib.util
import sys
import types
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from qwenpaw.schemas import RunStatus

import session_ops
from session_ops import session_idle


def _load_plugin_as_package():
    """plugin.py 用相对导入 from .session_ops，需以包形式加载。

    构造一个内存包 stew，让 plugin 与 session_ops 都归属它，避免污染真实模块名。
    """
    pkg = types.ModuleType("_regen_test_pkg")
    pkg.__path__ = [str(Path(__file__).parent)]
    sys.modules.setdefault("_regen_test_pkg", pkg)
    # session_ops 已被 import 为顶层名，挂到包下供相对导入复用
    sys.modules.setdefault("_regen_test_pkg.session_ops", session_ops)
    spec = importlib.util.spec_from_file_location(
        "_regen_test_pkg.plugin", Path(__file__).parent / "plugin.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_regen_test_pkg.plugin"] = mod
    spec.loader.exec_module(mod)
    return mod


plugin = _load_plugin_as_package()


class _FakeRow:
    """支持键访问，模拟 sqlite3.Row。"""

    def __init__(self, n):
        self._n = n

    def __getitem__(self, key):
        if key in ("n", 0):
            return self._n
        raise KeyError(key)


class _FakeCursor:
    def __init__(self, n):
        self._row = _FakeRow(n)

    def fetchone(self):
        return self._row


class _RecordingConn:
    """记录 SQL 与绑定参数，供 session_idle 断言过滤条件。"""

    def __init__(self, n=0):
        self.n = n
        self.calls = []

    def execute(self, sql, params=()):
        self.calls.append((" ".join(sql.split()), tuple(params)))
        return _FakeCursor(self.n)


class _FakeStore:
    def __init__(self, conn):
        self._conn = conn


class _FakeHandle:
    def __init__(self, store):
        self.store = store

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _FakeCatalog:
    def __init__(self, conn):
        self._conn = conn
        self._lease_kwargs = None

    def _lease(self, **kwargs):
        self._lease_kwargs = kwargs
        return _FakeHandle(_FakeStore(self._conn))


# ── session_idle ────────────────────────────────────────────────────────

def test_session_idle_sql_has_session_filter():
    conn = _RecordingConn(n=0)
    cat = _FakeCatalog(conn)
    assert session_idle(cat, "sid-1", "uid-1", "console") is True
    sql, params = conn.calls[0]
    assert "JOIN transcript_turns" in sql
    assert "t.session_id" in sql
    assert "turn.started" in sql
    assert params == ("sid-1",), params
    assert cat._lease_kwargs == {"session_id": "sid-1", "user_id": "uid-1",
                                 "channel": "console", "create": False}


def test_session_idle_false_when_running():
    conn = _RecordingConn(n=2)
    assert session_idle(_FakeCatalog(conn), "sid-1", "uid-1", "console") is False


def test_session_idle_false_when_catalog_unavailable():
    assert session_idle(None, "sid-1", "uid-1", "console") is False
    assert session_idle(MagicMock(spec=[]), "sid-1", "uid-1", "console") is False


# ── _regen_push_notice ──────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_push_notice_uses_send_text_not_send_event():
    cm = MagicMock()
    cm.send_text = AsyncMock()
    cm.send_event = AsyncMock()
    ws = MagicMock()
    ws.channel_manager = cm
    await plugin._regen_push_notice(ws, "console", "uid-1", "sid-1", "失败啦")
    cm.send_text.assert_awaited_once_with(
        channel="console", user_id="uid-1", session_id="sid-1", text="失败啦")
    cm.send_event.assert_not_awaited()


@pytest.mark.asyncio
async def test_push_notice_swallows_send_failure():
    cm = MagicMock()
    cm.send_text = AsyncMock(side_effect=RuntimeError("boom"))
    ws = MagicMock()
    ws.channel_manager = cm
    # 兜底失败绝不能再抛，掩盖原始异常
    await plugin._regen_push_notice(ws, "console", "uid-1", "sid-1", "失败啦")


@pytest.mark.asyncio
async def test_push_notice_no_ws_no_crash():
    await plugin._regen_push_notice(None, "console", "uid-1", "sid-1", "失败啦")


# ── _regen_stage2 成功路径 ─────────────────────────────────────────────

TARGET_CID = "target-cid-external-constant"
FRESH_CID = "fresh-cid-external-constant"


def _rounds_target_last():
    """抹除前复核用：target 仍是 context 最后一条 user（正常路径）。"""
    return [
        {"client_message_id": "older-cid", "text": "更早的问题"},
        {"client_message_id": TARGET_CID, "text": "打包的提示词"},
    ]


def _make_ws(send_event=False):
    cm = MagicMock()
    cm.send_text = AsyncMock()
    cm.send_event = AsyncMock()
    ws = MagicMock()
    ws.channel_manager = cm
    return ws, cm


@pytest.mark.asyncio
async def test_stage2_success_new_cid_and_clean_request_context():
    ws, cm = _make_ws()
    erase_result = {"success": True, "erased_turns": ["client:old"],
                    "rewound_text": "旧提示", "rewound_content": []}

    async def fake_stream(req):
        yield object()

    # stream_query 返回真 async generator；aclosing 能对其调用 aclose()
    ws.stream_query = MagicMock(side_effect=lambda req: fake_stream(req))

    with patch.object(plugin, "session_idle", return_value=True), \
         patch.object(plugin, "list_context_user_rounds", side_effect=lambda *a, **k: _rounds_target_last()), \
         patch.object(plugin, "erase_and_rewind", new=AsyncMock(return_value=erase_result)), \
         patch.object(plugin._uuid, "uuid4", return_value=MagicMock(hex=FRESH_CID)):
        await plugin._regen_stage2(ws, MagicMock(), "sid-1", "uid-1", "console",
                                   TARGET_CID, "打包的提示词")

    req = ws.stream_query.call_args.args[0]
    assert req["input"][0]["content"] == [{"type": "text", "text": "打包的提示词"}]
    assert req["input"][0]["metadata"]["qwenpaw_client_message_id"] == FRESH_CID
    assert FRESH_CID != TARGET_CID
    rc = req["request_context"]
    assert rc == {"source": "slash_regen"}, rc
    for k in ("regenerate_from", "delivery_id", "turn_id"):
        assert k not in rc
    cm.send_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_stage2_erases_target_with_include_after():
    ws, cm = _make_ws()
    erase_result = {"success": True, "erased_turns": ["client:old"],
                    "rewound_text": "旧", "rewound_content": []}

    async def fake_stream(req):
        yield object()

    ws.stream_query = MagicMock(side_effect=lambda req: fake_stream(req))
    erase = AsyncMock(return_value=erase_result)
    with patch.object(plugin, "session_idle", return_value=True), \
         patch.object(plugin, "list_context_user_rounds", side_effect=lambda *a, **k: _rounds_target_last()), \
         patch.object(plugin, "erase_and_rewind", new=erase), \
         patch.object(plugin._uuid, "uuid4", return_value=MagicMock(hex=FRESH_CID)):
        await plugin._regen_stage2(ws, MagicMock(), "sid-1", "uid-1", "console",
                                   TARGET_CID, "提示")

    erase.assert_awaited_once()
    kwargs = erase.call_args.kwargs
    assert kwargs["client_message_id"] == TARGET_CID
    assert kwargs["include_after"] is True


# ── _regen_stage2 失败路径 ─────────────────────────────────────────────

@pytest.mark.asyncio
async def test_stage2_stream_failure_sends_visible_notice():
    ws, cm = _make_ws()
    erase_result = {"success": True, "erased_turns": [], "rewound_text": "旧",
                    "rewound_content": []}

    async def failing_stream(req):
        raise RuntimeError("LLM 挂了")
        yield  # pragma: no cover - 让它成为 async generator

    ws.stream_query = MagicMock(side_effect=lambda req: failing_stream(req))
    with patch.object(plugin, "session_idle", return_value=True), \
         patch.object(plugin, "list_context_user_rounds", side_effect=lambda *a, **k: _rounds_target_last()), \
         patch.object(plugin, "erase_and_rewind", new=AsyncMock(return_value=erase_result)), \
         patch.object(plugin._uuid, "uuid4", return_value=MagicMock(hex=FRESH_CID)):
        await plugin._regen_stage2(ws, MagicMock(), "sid-1", "uid-1", "console",
                                   TARGET_CID, "提示")

    cm.send_text.assert_awaited_once()
    assert "失败" in cm.send_text.call_args.kwargs["text"]
    cm.send_event.assert_not_awaited()


@pytest.mark.asyncio
async def test_stage2_erase_failure_sends_notice_and_no_request():
    ws, cm = _make_ws()
    bad = {"success": False, "error": "会话有 2 个未完成的回合"}
    erase = AsyncMock(return_value=bad)
    with patch.object(plugin, "session_idle", return_value=True), \
         patch.object(plugin, "list_context_user_rounds", side_effect=lambda *a, **k: _rounds_target_last()), \
         patch.object(plugin, "erase_and_rewind", new=erase):
        await plugin._regen_stage2(ws, MagicMock(), "sid-1", "uid-1", "console",
                                   TARGET_CID, "提示")

    ws.stream_query.assert_not_called()
    cm.send_text.assert_awaited_once()
    assert "失败" in cm.send_text.call_args.kwargs["text"]


# ── 复审补测：两条 HIGH + 覆盖缺口 ─────────────────────────────────────

@pytest.mark.asyncio
async def test_stage2_ack_then_new_message_aborts_erase():
    """#4：ack 后用户又发消息（target 不再是末条 user）→ 放弃抹除，不发新请求。"""
    from qwenpaw.schemas import AgentResponse, RunStatus

    ws, cm = _make_ws()
    erase = AsyncMock(return_value={"success": True, "erased_turns": [],
                                    "rewound_text": "", "rewound_content": []})

    def rounds_with_new_msg():
        return _rounds_target_last() + [
            {"client_message_id": "new-msg-cid", "text": "ack 后新消息"},
        ]

    with patch.object(plugin, "session_idle", return_value=True), \
         patch.object(plugin, "list_context_user_rounds", side_effect=lambda *a, **k: rounds_with_new_msg()), \
         patch.object(plugin, "erase_and_rewind", new=erase):
        await plugin._regen_stage2(ws, MagicMock(), "sid-1", "uid-1", "console",
                                   TARGET_CID, "提示")

    erase.assert_not_awaited()
    ws.stream_query.assert_not_called()
    cm.send_text.assert_awaited_once()
    assert "取消" in cm.send_text.call_args.kwargs["text"]


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [RunStatus.Failed, RunStatus.Cancelled])
async def test_stage2_failed_response_sends_notice(status):
    """#3：宿主把 Failed/Cancelled 作为 item yield（不抛），drain 必须查 status 发提示。"""
    from qwenpaw.schemas import AgentResponse, RunStatus

    ws, cm = _make_ws()
    erase_result = {"success": True, "erased_turns": [], "rewound_text": "旧",
                    "rewound_content": []}

    async def failed_stream(req):
        yield AgentResponse(output=[], status=status)

    ws.stream_query = MagicMock(side_effect=lambda req: failed_stream(req))
    with patch.object(plugin, "session_idle", return_value=True), \
         patch.object(plugin, "list_context_user_rounds", side_effect=lambda *a, **k: _rounds_target_last()), \
         patch.object(plugin, "erase_and_rewind", new=AsyncMock(return_value=erase_result)), \
         patch.object(plugin._uuid, "uuid4", return_value=MagicMock(hex=FRESH_CID)):
        await plugin._regen_stage2(ws, MagicMock(), "sid-1", "uid-1", "console",
                                   TARGET_CID, "提示")

    cm.send_text.assert_awaited_once()
    assert "失败" in cm.send_text.call_args.kwargs["text"]


@pytest.mark.asyncio
async def test_stage2_idle_timeout_sends_notice_no_erase():
    """覆盖缺口：session_idle 持续 False → 超时发提示、绝不抹除。"""
    ws, cm = _make_ws()
    erase = AsyncMock()
    with patch.object(plugin, "session_idle", return_value=False), \
         patch.object(plugin.asyncio, "sleep", new=AsyncMock()), \
         patch.object(plugin, "erase_and_rewind", new=erase):
        await plugin._regen_stage2(ws, MagicMock(), "sid-1", "uid-1", "console",
                                   TARGET_CID, "提示")

    erase.assert_not_awaited()
    cm.send_text.assert_awaited_once()
    assert "超时" in cm.send_text.call_args.kwargs["text"]


@pytest.mark.asyncio
async def test_stage2_empty_prompt_sends_notice():
    """覆盖缺口：prompt_text 与 rewound_text 都空 → 放弃发提示。"""
    ws, cm = _make_ws()
    erase_result = {"success": True, "erased_turns": [], "rewound_text": "",
                    "rewound_content": []}
    with patch.object(plugin, "session_idle", return_value=True), \
         patch.object(plugin, "list_context_user_rounds", side_effect=lambda *a, **k: _rounds_target_last()), \
         patch.object(plugin, "erase_and_rewind", new=AsyncMock(return_value=erase_result)):
        await plugin._regen_stage2(ws, MagicMock(), "sid-1", "uid-1", "console",
                                   TARGET_CID, "")

    ws.stream_query.assert_not_called()
    cm.send_text.assert_awaited_once()
    assert "提示词" in cm.send_text.call_args.kwargs["text"]


@pytest.mark.asyncio
async def test_stage2_erase_retries_six_times_on_guard():
    """覆盖缺口：护栏错误连续 6 次后才放弃（range(6) 改小会红）。"""
    ws, cm = _make_ws()
    bad = {"success": False, "error": "会话有 1 个未完成的回合"}
    erase = AsyncMock(return_value=bad)
    with patch.object(plugin, "session_idle", return_value=True), \
         patch.object(plugin, "list_context_user_rounds", side_effect=lambda *a, **k: _rounds_target_last()), \
         patch.object(plugin, "erase_and_rewind", new=erase), \
         patch.object(plugin.asyncio, "sleep", new=AsyncMock()):
        await plugin._regen_stage2(ws, MagicMock(), "sid-1", "uid-1", "console",
                                   TARGET_CID, "提示")

    assert erase.await_count == 6
    ws.stream_query.assert_not_called()


@pytest.mark.asyncio
async def test_push_notice_swallow_asserts_send_attempted():
    """D 路：swallow 测试要有牙——确认 send_text 确实被调用后才吞异常。"""
    cm = MagicMock()
    cm.send_text = AsyncMock(side_effect=RuntimeError("boom"))
    ws = MagicMock()
    ws.channel_manager = cm
    await plugin._regen_push_notice(ws, "console", "uid-1", "sid-1", "失败啦")
    cm.send_text.assert_awaited_once()


# ── 发信后刷新气泡（_push_refresh_bubble + stage2 finally）──────────────

@pytest.mark.asyncio
async def test_push_refresh_bubble_format_and_sticky():
    """刷新气泡：反查 chat_id 成功 → 两行格式 + sticky=True。"""
    import types

    match = types.SimpleNamespace(chat=types.SimpleNamespace(id="real-chat-uuid-123"))

    async def fake_find(config, sid, agent_id):
        assert sid == "sid-1"
        assert agent_id == "agent-x"
        return [match]

    push = AsyncMock()
    ws = MagicMock()
    ws.agent_id = "agent-x"
    with patch("qwenpaw.config.utils.load_config", return_value=object()), \
         patch("qwenpaw.app.chats.resolver.find_chat_matches", new=fake_find), \
         patch("qwenpaw.app.console_push_store.append", new=push):
        await plugin._push_refresh_bubble(ws, "sid-1", "uid-1", "console")

    push.assert_awaited_once()
    args, kwargs = push.call_args
    assert args[0] == "stq:real-chat-uuid-123"  # 按会话 channel stq:<chat_id>
    assert args[1] == "[SessionTools刷新]\nchat_id=real-chat-uuid-123"
    assert kwargs.get("sticky") is True


@pytest.mark.asyncio
async def test_push_refresh_bubble_unknown_when_no_match():
    """反查无匹配 → chat_id=unknown（不降级用 sid），仍推气泡。"""
    async def fake_find(config, sid, agent_id):
        return []

    push = AsyncMock()
    ws = MagicMock()
    ws.agent_id = "agent-x"
    with patch("qwenpaw.config.utils.load_config", return_value=object()), \
         patch("qwenpaw.app.chats.resolver.find_chat_matches", new=fake_find), \
         patch("qwenpaw.app.console_push_store.append", new=push):
        await plugin._push_refresh_bubble(ws, "sid-1", "uid-1", "console")

    assert push.call_args.args[1] == "[SessionTools刷新]\nchat_id=unknown"


@pytest.mark.asyncio
async def test_push_refresh_bubble_swallows_push_failure():
    """push 失败不抛（尽力投递，不阻断 regen）。"""
    async def fake_find(config, sid, agent_id):
        return []

    push = AsyncMock(side_effect=RuntimeError("boom"))
    ws = MagicMock()
    ws.agent_id = "agent-x"
    with patch("qwenpaw.config.utils.load_config", return_value=object()), \
         patch("qwenpaw.app.chats.resolver.find_chat_matches", new=fake_find), \
         patch("qwenpaw.app.console_push_store.append", new=push):
        await plugin._push_refresh_bubble(ws, "sid-1", "uid-1", "console")  # 不抛即过


@pytest.mark.asyncio
async def test_stage2_success_pushes_refresh_bubble():
    """发信成功 → finally 推刷新气泡。"""
    ws, cm = _make_ws()

    async def fake_stream(req):
        yield object()

    ws.stream_query = MagicMock(side_effect=lambda req: fake_stream(req))
    refresh = AsyncMock()
    with patch.object(plugin, "session_idle", return_value=True), \
         patch.object(plugin, "list_context_user_rounds", side_effect=lambda *a, **k: _rounds_target_last()), \
         patch.object(plugin, "erase_and_rewind", new=AsyncMock(return_value={"success": True, "erased_turns": [], "rewound_text": "旧", "rewound_content": []})), \
         patch.object(plugin._uuid, "uuid4", return_value=MagicMock(hex=FRESH_CID)), \
         patch.object(plugin, "_push_refresh_bubble", new=refresh):
        await plugin._regen_stage2(ws, MagicMock(), "sid-1", "uid-1", "console", TARGET_CID, "提示")

    refresh.assert_awaited_once()
    assert refresh.call_args.args[1] == "sid-1"


@pytest.mark.asyncio
async def test_stage2_stream_failure_still_pushes_refresh_bubble():
    """发信抛异常 → finally 仍推刷新气泡（用户要求不管成功失败都推）。"""
    ws, cm = _make_ws()

    async def failing_stream(req):
        raise RuntimeError("LLM 挂了")
        yield

    ws.stream_query = MagicMock(side_effect=lambda req: failing_stream(req))
    refresh = AsyncMock()
    with patch.object(plugin, "session_idle", return_value=True), \
         patch.object(plugin, "list_context_user_rounds", side_effect=lambda *a, **k: _rounds_target_last()), \
         patch.object(plugin, "erase_and_rewind", new=AsyncMock(return_value={"success": True, "erased_turns": [], "rewound_text": "旧", "rewound_content": []})), \
         patch.object(plugin._uuid, "uuid4", return_value=MagicMock(hex=FRESH_CID)), \
         patch.object(plugin, "_push_refresh_bubble", new=refresh):
        await plugin._regen_stage2(ws, MagicMock(), "sid-1", "uid-1", "console", TARGET_CID, "提示")

    refresh.assert_awaited_once()
    cm.send_text.assert_awaited_once()  # 失败提示仍在


@pytest.mark.asyncio
async def test_stage2_no_send_no_refresh_bubble():
    """没走到发信（抹除失败）→ 不推刷新气泡。"""
    ws, cm = _make_ws()
    erase = AsyncMock(return_value={"success": False, "error": "抹除失败"})
    refresh = AsyncMock()
    with patch.object(plugin, "session_idle", return_value=True), \
         patch.object(plugin, "list_context_user_rounds", side_effect=lambda *a, **k: _rounds_target_last()), \
         patch.object(plugin, "erase_and_rewind", new=erase), \
         patch.object(plugin, "_push_refresh_bubble", new=refresh):
        await plugin._regen_stage2(ws, MagicMock(), "sid-1", "uid-1", "console", TARGET_CID, "提示")

    refresh.assert_not_awaited()
    ws.stream_query.assert_not_called()


# ── 复审补测：三条"没发信不推刷新气泡"路径（防 finally 上移回归）──────

@pytest.mark.asyncio
async def test_no_refresh_bubble_on_idle_timeout():
    """idle 超时（没发信）→ 不推刷新气泡。"""
    ws, cm = _make_ws()
    refresh = AsyncMock()
    with patch.object(plugin, "session_idle", return_value=False), \
         patch.object(plugin.asyncio, "sleep", new=AsyncMock()), \
         patch.object(plugin, "_push_refresh_bubble", new=refresh):
        await plugin._regen_stage2(ws, MagicMock(), "sid-1", "uid-1", "console", TARGET_CID, "提示")
    refresh.assert_not_awaited()


@pytest.mark.asyncio
async def test_no_refresh_bubble_on_ack_new_message():
    """ack 后新消息（没发信）→ 不推刷新气泡。"""
    ws, cm = _make_ws()
    refresh = AsyncMock()

    def rounds_with_new():
        return _rounds_target_last() + [{"client_message_id": "new-msg", "text": "新"}]

    with patch.object(plugin, "session_idle", return_value=True), \
         patch.object(plugin, "list_context_user_rounds", side_effect=lambda *a, **k: rounds_with_new()), \
         patch.object(plugin, "_push_refresh_bubble", new=refresh):
        await plugin._regen_stage2(ws, MagicMock(), "sid-1", "uid-1", "console", TARGET_CID, "提示")
    refresh.assert_not_awaited()


@pytest.mark.asyncio
async def test_no_refresh_bubble_on_empty_prompt():
    """提示词为空（没发信）→ 不推刷新气泡。"""
    ws, cm = _make_ws()
    refresh = AsyncMock()
    with patch.object(plugin, "session_idle", return_value=True), \
         patch.object(plugin, "list_context_user_rounds", side_effect=lambda *a, **k: _rounds_target_last()), \
         patch.object(plugin, "erase_and_rewind", new=AsyncMock(return_value={"success": True, "erased_turns": [], "rewound_text": "", "rewound_content": []})), \
         patch.object(plugin, "_push_refresh_bubble", new=refresh):
        await plugin._regen_stage2(ws, MagicMock(), "sid-1", "uid-1", "console", TARGET_CID, "")
    refresh.assert_not_awaited()


@pytest.mark.asyncio
async def test_push_refresh_bubble_swallow_still_calls_push():
    """零断言补强：push 失败被吞，但确实尝试调用了一次 push_append。"""
    async def fake_find(config, sid, agent_id):
        return []

    push = AsyncMock(side_effect=RuntimeError("boom"))
    ws = MagicMock()
    ws.agent_id = "agent-x"
    with patch("qwenpaw.config.utils.load_config", return_value=object()), \
         patch("qwenpaw.app.chats.resolver.find_chat_matches", new=fake_find), \
         patch("qwenpaw.app.console_push_store.append", new=push):
        await plugin._push_refresh_bubble(ws, "sid-1", "uid-1", "console")
    push.assert_awaited_once()
