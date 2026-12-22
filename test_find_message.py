"""测试 session-tools 核心逻辑：turn 边界 / content / 身份 / 抹除内核 / 查看消息。

运行方式：
    pip install pytest pytest-asyncio
    pytest test_find_message.py -v
"""

import json
import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from pathlib import Path

from session_ops import (
    CLIENT_ID_KEY,
    _clean_content_blocks,
    _split_context_for_erase,
    _truncate_state_fields,
    erase_and_rewind,
    get_user_content,
    last_user_content,
    resolve_identity,
    strip_slash_command_prefix,
)


class TestGetUserContent:
    """regen 回灌：提取完整 content（含附件），兼容新旧消息格式。"""

    def test_plain_text_string(self):
        assert get_user_content({"content": "hello"}) == [
            {"type": "text", "text": "hello"}
        ]

    def test_empty_content(self):
        assert get_user_content({"content": ""}) == []
        assert get_user_content({"content": []}) == []

    def test_text_plus_image_attachment(self):
        msg = {"content": [
            {"type": "text", "text": "看图"},
            {"type": "image", "image_url": "/media/a.png"},
        ]}
        assert get_user_content(msg) == msg["content"]

    def test_text_plus_file_attachment(self):
        # 真实会话形态：原始附件块在 metadata.qwenpaw_original_user_content，
        # content 里只有 system-reminder / 下载提示等文本占位符。
        msg = {
            "role": "user",
            "content": [
                {"type": "text", "text": "看文件"},
                {"type": "text", "text": "<system-reminder>An attached file named 'a.pdf' is saved.</system-reminder>"},
                {"type": "text", "text": '用户上传文件 "a.pdf"，已经下载到 /media/a.pdf'},
            ],
            "metadata": {
                "qwenpaw_original_user_content": [
                    {"type": "text", "text": "看文件"},
                    {"type": "file", "file_name": "a.pdf", "file_url": "/media/a.pdf"},
                ]
            },
        }
        out = get_user_content(msg)
        assert len(out) == 2
        assert out[0] == {"type": "text", "text": "看文件"}
        # 宿主 file 分支读 file_name（不是 filename），metadata 原始块原样保留
        assert out[1]["file_name"] == "a.pdf"
        assert out[1]["file_url"] == "/media/a.pdf"
        assert "<system-reminder>" not in json.dumps(out, ensure_ascii=False)

    def test_falls_back_to_content_without_metadata(self):
        msg = {"content": [
            {"type": "text", "text": "纯文本"},
            {"type": "image", "image_url": "/media/x.png"},
        ]}
        assert get_user_content(msg) == msg["content"]

    def test_existing_filename_not_overridden(self):
        block = {"type": "file", "filename": "real.pdf",
                 "file_name": "other.pdf", "file_url": "/media/x"}
        out = get_user_content({"content": [block]})
        assert out[0]["filename"] == "real.pdf"

    def test_old_format_list_wrapped(self):
        inner = {"content": [
            {"type": "text", "text": "x"},
            {"type": "image", "image_url": "/media/x.png"},
        ]}
        assert get_user_content([inner, {}]) == inner["content"]

    def test_non_dict_blocks_dropped(self):
        msg = {"content": [{"type": "text", "text": "x"}, "junk", None]}
        assert get_user_content(msg) == [{"type": "text", "text": "x"}]

    def test_bad_shape_safe(self):
        assert get_user_content(None) == []
        assert get_user_content([]) == []
        assert get_user_content("junk") == []
        assert get_user_content({"content": 123}) == []

    def test_real_2_3_placeholder_rebuilt_to_file_block(self):
        """真实会话 idx16：附件只剩下载提示文本，需重建为 file 引用块。"""
        path = r"C:\Users\test\.qwenpaw\workspaces\default\media\eca00743a6604ca6b476a1fe51a76ce9_小玲.jpg"
        msg = {
            "role": "user",
            "content": [
                {"type": "text", "text": "我们来测试 会话工具，你只需回复ok9"},
                {"type": "text", "text": "用户上传文件，已经下载到 " + path},
            ],
            "metadata": {"qwenpaw_tag": "external_user_query"},
        }
        out = get_user_content(msg)
        assert len(out) == 2
        assert out[0] == {"type": "text", "text": "我们来测试 会话工具，你只需回复ok9"}
        # 图片必须重建为 image 块（宿主 image 分支才会猜出 image/jpeg，
        # 模型才能看到；file 分支是 octet-stream 认不出）
        assert out[1]["type"] == "image"
        assert out[1]["image_url"] == path
        assert "已经下载到" not in json.dumps(out, ensure_ascii=False)

    def test_real_2_3_data_block_plus_placeholder_no_duplicate(self):
        """真实会话 idx14：base64 data 块 + 下载提示 → 单个 file 块，不重复。"""
        path = r"C:\Users\test\.qwenpaw\workspaces\default\media\2e5eef73a92b47718bee6dc66b72cd96_小栖.jpeg"
        msg = {
            "content": [
                {"type": "text", "text": "我们来测试 会话工具，你只需回复ok8"},
                {"type": "data", "source": {
                    "type": "base64", "data": "/9j/4AAQ...", "media_type": "image/jpeg",
                }},
                {"type": "text", "text": "用户上传文件，已经下载到 " + path},
            ],
        }
        out = get_user_content(msg)
        assert len(out) == 2
        assert out[0]["text"] == "我们来测试 会话工具，你只需回复ok8"
        assert sum(1 for b in out if b.get("type") == "image") == 1
        assert out[1]["image_url"] == path
        assert not any(b.get("type") == "data" for b in out)

    def test_system_reminder_file_url_rebuilt(self):
        """旧会话 system-reminder 的 file:/// URL 形态也能重建。"""
        msg = {"content": [
            {"type": "text", "text": "看报告"},
            {"type": "text", "text": "<system-reminder>An attached file named '报告.txt' is saved into file:///C:/x/media/0123456789abcdef0123456789abcdef_%E6%8A%A5%E5%91%8A.txt.</system-reminder>"},
        ]}
        out = get_user_content(msg)
        assert len(out) == 2
        assert out[1]["type"] == "file"
        assert out[1]["file_name"] == "报告.txt"


    def test_english_upload_hint_rebuilt(self):
        """英文提示 User uploaded a file ... downloaded to <path>（H1）。"""
        msg = {"content": [{"type": "text", "text":
                            'User uploaded a file "a.jpg", downloaded to C:\\media\\a.jpg'}]}
        out = get_user_content(msg)
        assert len(out) == 1 and out[0]["type"] == "image"
        assert out[0]["image_url"] == "C:\\media\\a.jpg"

    def test_quoted_chinese_filename_hint(self):
        """中文提示带引号文件名：用户上传文件 "报告.txt"，已经下载到 ...（M1）。"""
        msg = {"content": [{"type": "text", "text":
                            '用户上传文件 "报告.txt"，已经下载到 C:\\media\\uuid_报告.txt'}]}
        out = get_user_content(msg)
        assert len(out) == 1 and out[0]["type"] == "file"
        assert out[0]["file_url"] == "C:\\media\\uuid_报告.txt"

    def test_path_with_spaces_not_truncated(self):
        """路径含空格不能被截断（M3）。"""
        msg = {"content": [{"type": "text", "text":
                            "用户上传文件，已经下载到 C:\\Users\\tester\\my docs\\report.pdf"}]}
        out = get_user_content(msg)
        assert len(out) == 1
        assert out[0]["file_url"] == "C:\\Users\\tester\\my docs\\report.pdf"

    def test_image_with_source_url_rebuilt(self):
        """image 块 source.url 必须重建，否则宿主不读、附件丢失（M5）。"""
        msg = {"content": [{"type": "image", "source": {
            "type": "url", "url": "C:\\media\\uuid_pic.png"}}]}
        out = get_user_content(msg)
        assert out[0]["type"] == "image"
        assert out[0]["image_url"] == "C:\\media\\uuid_pic.png"
        assert "source" not in out[0]

    def test_data_url_and_hint_deduped(self):
        """data(source.url) 与占位符指向同一文件 → 只一个块（M2）。"""
        msg = {"content": [
            {"type": "data", "source": {"type": "url", "url": "file:///C:/media/uuid_x.txt"}},
            {"type": "text", "text": "用户上传文件，已经下载到 /C:/media/uuid_x.txt"},
        ]}
        out = get_user_content(msg)
        assert len(out) == 1
        assert out[0]["file_url"].lstrip("/").replace("\\", "/") == "C:/media/uuid_x.txt"




class TestResolveIdentity:
    """身份加固：从 ChatSpec 解析真实 (user_id, channel)，不靠前端兜底。"""

    @pytest.mark.asyncio
    async def test_resolves_from_chatspec(self):
        cm = MagicMock()
        cm.get_chat_id_by_session = AsyncMock(return_value="chat-uuid")
        cm.get_chat = AsyncMock(
            return_value=MagicMock(user_id="alice", channel="wechat")
        )
        assert await resolve_identity(cm, "sid", "default", "console") == (
            "alice", "wechat"
        )

    @pytest.mark.asyncio
    async def test_no_chat_falls_back(self):
        cm = MagicMock()
        cm.get_chat_id_by_session = AsyncMock(return_value=None)
        assert await resolve_identity(cm, "sid", "default", "console") == (
            "default", "console"
        )

    @pytest.mark.asyncio
    async def test_wrong_frontend_uid_retried_without_filter(self):
        calls = []

        async def fake_lookup(**kw):
            calls.append(kw)
            return None if "user_id" in kw else "chat-uuid"

        cm = MagicMock()
        cm.get_chat_id_by_session = fake_lookup
        cm.get_chat = AsyncMock(
            return_value=MagicMock(user_id="alice", channel="console")
        )
        assert await resolve_identity(cm, "sid", "default", "console") == (
            "alice", "console"
        )
        assert calls[0]["user_id"] == "default"
        assert "user_id" not in calls[1]

    @pytest.mark.asyncio
    async def test_lookup_exception_falls_back(self):
        cm = MagicMock()
        cm.get_chat_id_by_session = AsyncMock(side_effect=RuntimeError("boom"))
        assert await resolve_identity(cm, "sid", "u", "c") == ("u", "c")

    @pytest.mark.asyncio
    async def test_no_chat_manager(self):
        assert await resolve_identity(None, "sid", "u", "c") == ("u", "c")


class TestRegenTranscript:
    """v3.0 / P0：新会话 regen 走 transcript 公开 API（catalog）。"""

    def test_client_id_key_constant(self):
        assert CLIENT_ID_KEY == "qwenpaw_client_message_id"


class TestSdkArgs:
    """v2.10 slash 参数：SDK 实测传入含命令前缀，需剥离。"""

    def test_strip_prefix(self):
        assert strip_slash_command_prefix("/noreply hello", "noreply") == "hello"
        assert strip_slash_command_prefix("/rewind 3", "rewind") == "3"
        assert strip_slash_command_prefix("  /NOREPLY hi  ", "noreply") == "hi"

    def test_no_prefix(self):
        assert strip_slash_command_prefix("hello", "noreply") == "hello"
        assert strip_slash_command_prefix("", "rewind") == ""


class TestLastUserContent:
    """v2.10 slash regen：transcript block → SDK ContentBlock 字段过滤。"""

    @pytest.mark.asyncio
    async def test_blocks_are_sdk_compatible(self):
        # 模拟 transcript 的 TextContent.model_dump（含宿主内部字段）
        block = MagicMock()
        block.model_dump.return_value = {
            "type": "text", "text": "hello", "delta": False,
            "index": None, "status": "created", "object": "content", "msg_id": None,
        }
        msg = MagicMock()
        msg.role = "user"
        msg.content = [block]
        msg.id = "mid-1"
        msg.metadata = {"original_id": "mid-1"}
        cat = MagicMock()
        cat.get_page.return_value = MagicMock(messages=[msg])
        out = await last_user_content(cat, "sid", "u", "c")
        assert out is not None
        # 关键断言：返回 block 已剥离宿主内部字段（delta/index/status/object/msg_id），
        # 只剩 SDK ContentBlock 接受的白名单字段——无需 qwenpaw 包即可验证过滤逻辑
        b = out["content"][0]
        assert b["text"] == "hello"
        assert b["type"] == "text"
        assert set(b.keys()).isdisjoint({"delta", "index", "status", "object", "msg_id"})


# ── 抹除式历史回退内核（全抹除方案）──────────────────────────────────────

class TestContentBlockCleaning:
    """content block 清洗白名单（防 v2.10.2 的宿主内部字段 TypeError）。"""

    def test_strips_host_internal_fields(self):
        raw = [{
            "type": "text", "text": "hello",
            "delta": False, "index": None, "status": None,
            "object": "content", "msg_id": None,
        }]
        out = _clean_content_blocks(raw)
        assert out == [{"type": "text", "text": "hello"}]

    def test_defaults_type_to_text(self):
        out = _clean_content_blocks([{"text": "no type"}])
        assert out[0]["type"] == "text"
        assert out[0]["text"] == "no type"

    def test_empty(self):
        assert _clean_content_blocks([]) == []
        assert _clean_content_blocks(None) == []


class TestTruncateStateFields:
    """抹除后逐字段清理（summary/scroll/reply_id/auto_memory）。"""

    def test_clears_all_stale_fields(self):
        state = {"agent": {
            "scroll": {"continuation_summary": "old"},
            "state": {
                "context": [{"role": "user"}],
                "summary": "被抹除轮的摘要",
                "middle_context": {
                    "qwenpaw_auto_memory_turn_state": {"x": 1},
                    "qwenpaw_steer_boundary": {"keep": True},
                },
                "reply_context": {"reply_id": "abc", "cur_iter": 2},
            },
        }}
        out = _truncate_state_fields(state)
        inner = out["agent"]["state"]
        assert inner["summary"] == "被抹除轮的摘要"  # /compact 唯一完整摘要，必须保留
        assert "scroll" not in out["agent"]
        assert "qwenpaw_auto_memory_turn_state" not in inner["middle_context"]
        assert inner["middle_context"]["qwenpaw_steer_boundary"] == {"keep": True}
        # reply_id 是必填 str（default_factory），不能设 None——删键让 load 时补新 id
        assert "reply_id" not in inner["reply_context"]
        assert inner["reply_context"]["cur_iter"] == 2  # 非陈旧字段保留

    def test_tolerates_missing_keys(self):
        out = _truncate_state_fields({"agent": {"state": {}}})
        assert "summary" not in out["agent"]["state"]  # 不新建也不清空


class TestEraseAndRewindGuards:
    """内核防御分支（无需真实 DB）。核心 SQL 由副本实验脚本取证。"""

    @pytest.mark.asyncio
    async def test_no_lease(self):
        res = await erase_and_rewind(None, "sid", "u", "c", message_id="m")
        assert res["success"] is False
        assert "无 _lease" in res["error"]

    @pytest.mark.asyncio
    async def test_catalog_without_lease(self):
        cat = MagicMock()
        del cat._lease  # 确保 getattr 拿不到
        res = await erase_and_rewind(cat, "sid", "u", "c", message_id="m")
        assert res["success"] is False

    @pytest.mark.asyncio
    async def test_handle_none(self):
        from contextlib import contextmanager
        cat = MagicMock()
        @contextmanager
        def lease(**kw):
            yield None
        cat._lease = lease
        res = await erase_and_rewind(cat, "sid", "u", "c", message_id="m")
        assert res["success"] is False
        assert "句柄" in res["error"]

    @pytest.mark.asyncio
    async def test_target_not_found(self):
        from contextlib import contextmanager
        cat = MagicMock()
        handle = MagicMock()
        handle.store.find_turn_for_message.return_value = None
        @contextmanager
        def lease(**kw):
            yield handle
        cat._lease = lease
        res = await erase_and_rewind(cat, "sid", "u", "c", message_id="no-such")
        assert res["success"] is False
        assert "定位" in res["error"]


class TestSplitContextForErase:
    """context 切分守门：delete 中间轮必须保留后续（防反向掩耳盗铃）。"""

    # 6 轮：U0 A0 U1 A1 U2 A2（U=user, A=assistant）
    CTX = ["U0", "A0", "U1", "A1", "U2", "A2"]

    def test_regen_rewind_truncates_to_target(self):
        # 目标 U1 (idx2) → 只留 U0/A0
        out = _split_context_for_erase(self.CTX, cut=2, ctx_end=4, include_after=True)
        assert out == ["U0", "A0"]

    def test_delete_middle_turn_keeps_later_turns(self):
        # 目标 U1 (idx2)+其 A1 (idx3) → 挖掉 [2,4)，保留 U0/A0 与 U2/A2
        out = _split_context_for_erase(self.CTX, cut=2, ctx_end=4, include_after=False)
        assert out == ["U0", "A0", "U2", "A2"]

    def test_delete_last_turn_equals_truncate(self):
        # 目标是最后一轮 U2 (idx4) → ctx_end=len → 等价于截断到 U0/A0/U1/A1
        out = _split_context_for_erase(self.CTX, cut=4, ctx_end=6, include_after=False)
        assert out == ["U0", "A0", "U1", "A1"]

    def test_does_not_mutate_input(self):
        ctx = list(self.CTX)
        _split_context_for_erase(ctx, cut=2, ctx_end=4, include_after=False)
        assert ctx == self.CTX


class TestTruncatedStateLoadable:
    """抹除后的 state 必须能被 AgentState.model_validate 加载（防 reply_id=None 崩溃）。"""

    def test_truncated_state_passes_agentstate_validation(self):
        from agentscope.state import AgentState
        state = {"agent": {
            "state": {
                "context": [{"role": "user", "name": "user", "content": [{"type": "text", "text": "hi"}]}],
                "summary": "被驱逐上下文的唯一完整摘要",
                "middle_context": {"qwenpaw_auto_memory_turn_state": {"x": 1}},
                "reply_context": {"reply_id": "old-id", "cur_iter": 3,
                                  "structured_schema": None, "structured_output": None},
                "permission_context": {}, "tool_context": {}, "tasks_context": {},
                "session_id": "sid",
            },
        }}
        _truncate_state_fields(state)
        # model_validate 报错即失败——这是 reply_id=None bug 的守门
        loaded = AgentState.model_validate(state["agent"]["state"])
        assert isinstance(loaded.reply_id, str) and loaded.reply_id  # default_factory 补了新 id
        assert loaded.summary == "被驱逐上下文的唯一完整摘要"


class TestGetMessageFromTranscript:
    """查看消息按钮：transcript 分页检索，只按 client_message_id 定位。"""

    def _msg(self, mid, role, ts, cid=None):
        m = MagicMock()
        m.id = mid
        m.role = role
        m.metadata = {CLIENT_ID_KEY: cid or mid, "timestamp": ts}
        m.model_dump.return_value = {
            "id": mid, "role": role, "content": [{"type": "text", "text": "x"}],
            "metadata": m.metadata,
        }
        return m

    def test_find_by_client_id_across_pages(self):
        from session_ops import get_message_from_transcript
        # 第一页 1 条（最新），第二页 2 条（含目标）
        old = self._msg("old-id", "user", "2026-01-01T00:00:00+00:00", "cid-old")
        target = self._msg("target-id", "user", "2026-01-01T01:00:00+00:00", "cid-target")
        p1 = MagicMock(messages=[old], has_more=True, next_before="cursor-1")
        p2 = MagicMock(messages=[target], has_more=False, next_before=None)
        cat = MagicMock()
        cat.get_page.side_effect = [p1, p2]
        idx, d = get_message_from_transcript(
            cat, "sid", "u", "c", client_message_id="cid-target",
        )
        assert d is not None and d["id"] == "target-id"  # 翻到第 2 页才找到
        assert cat.get_page.call_count == 2

    def test_signature_only_client_id(self):
        """helper 签名只有 client_message_id——original_id/created_at 已废弃。"""
        import inspect
        from session_ops import get_message_from_transcript
        params = inspect.signature(get_message_from_transcript).parameters
        assert "client_message_id" in params
        assert "original_id" not in params
        assert "created_at" not in params

    def test_not_found(self):
        from session_ops import get_message_from_transcript
        page = MagicMock(messages=[self._msg("x", "user", "2026-01-01T00:00:00+00:00", "cid-x")],
                         has_more=False, next_before=None)
        cat = MagicMock(); cat.get_page.return_value = page
        assert get_message_from_transcript(cat, "sid", "u", "c", client_message_id="nope") == (None, None)

    def test_none_catalog(self):
        from session_ops import get_message_from_transcript
        assert get_message_from_transcript(None, "sid", "u", "c", client_message_id="x") == (None, None)

    def test_no_client_id_returns_none(self):
        """client_message_id 空 → 直接返回 (None, None)，不发请求。"""
        from session_ops import get_message_from_transcript
        cat = MagicMock()
        assert get_message_from_transcript(cat, "sid", "u", "c") == (None, None)
        cat.get_page.assert_not_called()


    def _pos_msg(self, mid, role, cid, turn_id, ordinal):
        m = self._msg(mid, role, "2026-01-01T00:00:00+00:00", cid)
        m.metadata["qwenpaw_transcript_position"] = {
            "turn_id": turn_id, "turn_seq": 11, "ordinal": ordinal,
        }
        return m

    def test_find_by_nested_cid(self):
        """legacy 老会话：cid 藏在 metadata.metadata 嵌套层。"""
        from session_ops import get_message_from_transcript
        target = self._msg("legacy-user", "user", "2026-01-01T01:00:00+00:00")
        target.metadata.pop(CLIENT_ID_KEY)  # legacy 气泡顶层无 cid
        target.metadata["metadata"] = {"qwenpaw_client_message_id": "cid-legacy"}
        page = MagicMock(messages=[target], has_more=False, next_before=None)
        cat = MagicMock(); cat.get_page.return_value = page
        idx, d = get_message_from_transcript(
            cat, "sid", "u", "c", client_message_id="cid-legacy",
        )
        assert d is not None and d["id"] == "legacy-user" and idx == 0

    def test_find_by_turn_id_ordinal_zero(self):
        """仅 turn_id 时命中 ordinal==0 的 user 首条，不误中多片段 assistant。"""
        from session_ops import get_message_from_transcript
        a1 = self._pos_msg("assistant-1", "assistant", None, "legacy:11", 1)
        u = self._pos_msg("user-11", "user", "cid-11", "legacy:11", 0)
        a2 = self._pos_msg("assistant-2", "assistant", None, "legacy:11", 2)
        page = MagicMock(messages=[a1, u, a2], has_more=False, next_before=None)
        cat = MagicMock(); cat.get_page.return_value = page
        idx, d = get_message_from_transcript(cat, "sid", "u", "c", turn_id="legacy:11")
        assert d is not None and d["id"] == "user-11" and idx == 1

    def _two_key_cat(self, cid_turn):
        store = MagicMock()
        store.find_turn_for_message.return_value = cid_turn
        cat = MagicMock()
        cat._lease.return_value.__enter__.return_value = MagicMock(store=store)
        cat._lease.return_value.__exit__.return_value = False
        return cat

    def test_two_keys_same_turn_uses_turn_id(self):
        """两键归属一致时按唯一 turn_id + ordinal==0 命中，cid 多命中不短路。"""
        from session_ops import get_message_from_transcript
        u = self._pos_msg("user-11", "user", "cid-11", "legacy:11", 0)
        dup = self._pos_msg("assistant-11", "assistant", "cid-11", "legacy:11", 1)
        page = MagicMock(messages=[dup, u], has_more=False, next_before=None)
        cat = self._two_key_cat("legacy:11")
        cat.get_page.return_value = page
        idx, d = get_message_from_transcript(
            cat, "sid", "u", "c", client_message_id="cid-11", turn_id="legacy:11",
        )
        assert d is not None and d["id"] == "user-11" and idx == 1

    def test_two_keys_conflict_raises(self):
        """两键指向不同回合时显式报错，不静默返回任一回合的消息。"""
        from session_ops import get_message_from_transcript
        import pytest
        cat = self._two_key_cat("legacy:5")
        with pytest.raises(ValueError, match="指向不同回合"):
            get_message_from_transcript(
                cat, "sid", "u", "c", client_message_id="cid-5", turn_id="legacy:11",
            )

    def test_page_limit_exhausted_raises(self):
        """分页耗尽上限时显式报错（→409），不静默伪装 404。"""
        from session_ops import get_message_from_transcript
        import pytest
        page = MagicMock(messages=[self._msg("x", "user", "t", "cid-x")],
                         has_more=True, next_before="cursor")
        cat = MagicMock(); cat.get_page.return_value = page
        with pytest.raises(ValueError, match="超出分页查找上限"):
            get_message_from_transcript(cat, "sid", "u", "c", turn_id="legacy:11")
        assert cat.get_page.call_count == 1000

    def test_no_position_turn_id_returns_none(self):
        """无 qwenpaw_transcript_position 的消息不崩，turn_id-only 返回 (None, None)。"""
        from session_ops import get_message_from_transcript
        page = MagicMock(messages=[self._msg("x", "user", "t", "cid-x")],
                         has_more=False, next_before=None)
        cat = MagicMock(); cat.get_page.return_value = page
        assert get_message_from_transcript(cat, "sid", "u", "c", turn_id="legacy:11") == (None, None)

