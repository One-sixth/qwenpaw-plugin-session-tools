"""会话操作核心（v2.12.0：纯 transcript 路径）。

抹除内核 erase_and_rewind 走宿主 transcript store（find_turn_for_message /
event_log / rebuild_projections / replace_runtime_state）；定位键为
client_message_id 或 turn_id（legacy 老会话形如 legacy:N）。legacy JSON 读写
（SessionOperator / SafeJSONSession）已全部移除。
get_user_content / 媒体重建等通用能力保留。
"""

import json
import logging
import re
from pathlib import Path
from typing import Any, Dict
from urllib.parse import unquote

logger = logging.getLogger(__name__)


# 宿主写盘时把附件转成给模型看的文本占位符，同时把原文件留在 media 目录。
# 两种占位符形态（见 real session idx14/idx16 与旧会话 system-reminder）：
#   用户上传文件，已经下载到 C:\...\media\<uuid>_<name>.jpg
#   <system-reminder>An attached file named 'x' is saved into file:///C:/... </system-reminder>
_MEDIA_HINT_RE = re.compile(
    r"(?:"
    r"用户上传文件(?:\s+\"[^\"]*\")?[，,]?\s*已经下载到\s*"   # 中文（可带 "文件名"）
    r"|User uploaded a file[^\n]*?,\s*downloaded to\s*"        # 英文
    r"|An attached file named\s+'[^']*'\s+is saved into\s+file:///"  # system-reminder
    r")\s*(.+?)(?=\s*</system-reminder>|$)",                   # 路径可含空格，取到行尾
    re.IGNORECASE,
)
# media 文件名形如 <32位hex>_原名.ext
_MEDIA_UUID_PREFIX_RE = re.compile(r"^[0-9a-f]{32}_")

# 宿主发送路径 ri() 按 MIME 分型：image→image_url / video→video_url /
# audio→data / 其他→file。媒体类型猜错会让模型看不到图像（file 分支硬编码
# application/octet-stream，image 分支才会 mimetypes 猜出 image/jpeg）。

def _normalize_media_url(path: str) -> str:
    """归一化媒体路径供去重：解码、去 file:// 前缀、去前导 /、统一分隔符。"""
    s = unquote(path or "")
    if s.startswith("file:///"):
        s = s[8:]
    elif s.startswith("file://"):
        s = s[7:]
    s = s.lstrip("/").replace("\\", "/")
    return s.rstrip(".")



_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".tiff",
               ".tif", ".svg", ".ico", ".heic", ".heif", ".avif"}
_VIDEO_EXTS = {".mp4", ".webm", ".mov", ".avi", ".mkv", ".m4v", ".mpeg",
               ".mpg", ".flv", ".3gp"}
_AUDIO_EXTS = {".mp3", ".wav", ".ogg", ".m4a", ".flac", ".aac", ".opus",
               ".wma", ".aiff", ".amr"}


def _media_hint_path(text: str) -> str | None:
    """从给模型的文本占位符里提取已上传媒体的本地路径。"""
    m = _MEDIA_HINT_RE.search(text or "")
    return m.group(1) if m else None


def _rebuild_media_block(path: str) -> dict | None:
    """用已上传的媒体路径重建附件块（不重新上传文件）。

    必须与宿主发送路径 ri() 的分型一致：image/video/audio 用各自 URL 字段，
    其余才是 file 块。关键：file 分支会把 media_type 硬编码成
    application/octet-stream（模型认不出图像），而 image 分支会用
    mimetypes.guess_type 猜出 image/jpeg——所以图片**必须**重建为 image 块，
    否则 regen 后模型看不到图像、界面也不显示附件卡片。
    宿主 _ensure_url_scheme 会把本地路径 / 盘符自动转成 file://。
    """
    if not path:
        return None
    # 无条件 unquote：file:/// 形态的占位符路径可能带 %E6%8A%A5 编码，
    # 而正则已吃掉 file:/// 前缀，不能靠 startswith("file:") 判断。
    cleaned = unquote(path)
    if cleaned.startswith("file:///"):
        cleaned = cleaned[8:]
    elif cleaned.startswith("file://"):
        cleaned = cleaned[7:]
    # 仅在 system-reminder 形态（路径来自 file:/// 且以句点收尾）剥尾点；
    # 普通路径原名可能合法地以 "." 结尾，不能无条件剥。
    if cleaned.endswith(".") and not Path(cleaned).suffix:
        cleaned = cleaned.rstrip(".")
    suffix = Path(cleaned).suffix.lower()
    if suffix in _IMAGE_EXTS:
        return {"type": "image", "image_url": cleaned}
    if suffix in _VIDEO_EXTS:
        return {"type": "video", "video_url": cleaned}
    if suffix in _AUDIO_EXTS:
        return {"type": "audio", "data": cleaned}
    name = Path(cleaned.replace("/", "\\")).name
    name = _MEDIA_UUID_PREFIX_RE.sub("", name) or name
    return {"type": "file", "file_url": cleaned, "file_name": name}


def get_user_content(msg: Any) -> list:
    """重建用户消息 content，供 regen 原样回灌 POST /api/console/chat。

    QwenPaw 2.3 的真实形态（见会话文件）：用户上传的附件以
    ``type:data``(base64) 写在 content 里，旁边配一句给模型看的文本占位符
    「用户上传文件，已经下载到 C:\\...\\media\\<uuid>_<name>.jpg」，原文件
    留在 media 目录。旧版本则把原始块存进 metadata.qwenpaw_original_user_content。

    两种形态都要处理：
    - 优先用 metadata 里的原始块（若存在）；
    - 否则从 content 重建：过滤文本占位符、把 data/image 块与占位符路径按
      扩展名分型转成 image(image_url)/video(video_url)/audio(data)/
      file(file_url+file_name) 块（与宿主网页发送路径 ri() 一致，图片必须
      是 image 块，否则宿主的 file 分支会标成 octet-stream 让模型看不到图）。
      本地路径宿主会自动拼 file://，无需重新上传。
    """
    if isinstance(msg, list) and msg:
        msg = msg[0]
    if not isinstance(msg, dict):
        return []
    metadata = msg.get("metadata")
    original = (
        metadata.get("qwenpaw_original_user_content")
        if isinstance(metadata, dict) else None
    )
    if isinstance(original, list) and original:
        return [dict(b) for b in original if isinstance(b, dict)]

    content = msg.get("content", "")
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content else []
    if not isinstance(content, list):
        return []

    result: list = []
    for block in content:
        if not isinstance(block, dict):
            continue
        btype = block.get("type")
        if btype == "text":
            text = block.get("text", "")
            if not text:
                continue
            # 文本占位符转成 file 引用块：它本身只是提示，附件本体在 media 目录，
            # 回灌 file_url 让宿主拼 file:// 即可，无需重新上传。
            hint = _media_hint_path(text)
            if hint:
                fb = _rebuild_media_block(hint)
                if fb:
                    result.append(fb)
                continue
            result.append({"type": "text", "text": text})
        elif btype == "file":
            # 原样保留 file 块（宿主读 file_name，不做 filename 归一化）
            result.append(dict(block))
        elif btype == "image":
            # 宿主 image 分支只读顶层 image_url，不读 source.url——
            # 若块是 {type:image, source:{url:...}} 必须重建，否则被丢弃。
            url = block.get("image_url") or (block.get("source") or {}).get("url")
            if url:
                result.append(_rebuild_media_block(url) or dict(block))
            else:
                result.append(dict(block))
        elif btype == "data":
            source = block.get("source") or {}
            url = source.get("url")
            fb = _rebuild_media_block(url) if url else None
            if fb:
                result.append(fb)
            # base64 无 url 的 data 块跳过——附件由旁边的文本占位符重建，
            # 避免把整段 base64 回灌撑爆请求。
    # 去重：data 块带 url 与文本占位符可能指向同一文件。URL 先归一化
    # （去 file://、前导 /、解码、统一分隔符）避免 /C:/ 与 C:/ 判成两个。
    seen = set()
    unique = []
    for b in result:
        raw = (b.get("file_url") or b.get("image_url") or
               b.get("video_url") or b.get("data") or "")
        media_key = _normalize_media_url(raw) if raw else ""
        # 无 URL 且无文本的块（如只有 file_id）不去重，避免误删不同附件
        if media_key:
            key = (b.get("type"), media_key)
        elif b.get("text"):
            key = ("text", b["text"])
        else:
            unique.append(b)
            continue
        if key in seen:
            continue
        seen.add(key)
        unique.append(b)
    return unique


async def resolve_identity(chat_manager, session_id: str, user_id: str,
                           channel: str) -> tuple[str, str]:
    """从宿主 ChatManager 的 ChatSpec 解析会话真实 (user_id, channel)。

    前端 window.currentUserId / currentChannel 已废弃、恒返回 default/console；
    多用户部署下用兜底值会让 session 文件定位与 POST /console/chat 发到不同 chat。
    解析顺序：先带 user_id 过滤查（用户隔离），查不到再不带过滤查一次（前端
    user_id 是错兜底时的纠正路径）；仍未注册则降级用请求参数。
    """
    if chat_manager is None:
        return user_id, channel or "console"
    chat_id = None
    try:
        chat_id = await chat_manager.get_chat_id_by_session(
            session_id=session_id, channel=channel or "console",
            user_id=user_id or None,
        )
    except Exception:
        logger.debug("按 user_id 反查 chat 失败，尝试不带过滤", exc_info=True)
    if not chat_id:
        try:
            chat_id = await chat_manager.get_chat_id_by_session(
                session_id=session_id, channel=channel or "console",
            )
        except Exception:
            logger.debug("不带 user_id 反查 chat 失败", exc_info=True)
    if chat_id:
        try:
            chat = await chat_manager.get_chat(chat_id)
            if chat is not None and getattr(chat, "user_id", None) and getattr(chat, "channel", None):
                return chat.user_id, chat.channel
        except Exception:
            logger.debug("读取 ChatSpec 身份失败", exc_info=True)
    return user_id, channel or "console"




# ── transcript 会话分流 / client id 常量 ──────────────────────────────────

# 宿主写入 user 消息 metadata 的 client id 键（runtime/console_turn_state.py:13）。
# 抹除内核用它定位 context 截断点；前端也用它辅助定位 turn。
CLIENT_ID_KEY = "qwenpaw_client_message_id"

async def last_user_content(
    catalog: Any,
    session_id: str,
    user_id: str,
    channel: str,
    limit: int = 100,
) -> Dict[str, Any] | None:
    """从 transcript 取最后一个 user 消息的完整 content + client id + turn_id。

    供 SDK slash regen 用（非 console 通道无 HTTP 端点，需就地取原文后 replace_input）。
    走 catalog.get_page 公开 API，返回 {"content": blocks, "client_message_id", "turn_id",
    "message_id"}；取不到返回 None。
    """
    if catalog is None:
        return None
    try:
        page = catalog.get_page(
            session_id=session_id, user_id=user_id, channel=channel, limit=limit,
        )
        if page is None:
            return None
        msgs = getattr(page, "messages", []) or []
        for msg in reversed(msgs):
            if getattr(msg, "role", None) != "user":
                continue
            content = getattr(msg, "content", None)
            if content is None:
                continue
            blocks: list[Any] = []
            # 只保留 SDK ContentBlock 接受的字段：transcript TextContent.dump 含
            # delta/index/status/object/msg_id 等宿主内部字段，直传 ContentBlock(**b) 会 TypeError。
            allowed = {"type", "text", "attachment", "id", "name",
                       "arguments", "output", "state", "metadata", "attributes"}
            for block in content:
                raw = block if isinstance(block, dict) else None
                if raw is None:
                    try:
                        raw = block.model_dump(mode="json")
                    except Exception:
                        raw = {"type": "text", "text": str(block)}
                clean = {k: v for k, v in raw.items() if k in allowed}
                if not clean.get("type"):
                    clean["type"] = "text"
                blocks.append(clean)
            if not blocks:
                continue
            meta = getattr(msg, "metadata", None) or {}
            pos = meta.get("qwenpaw_transcript_position") or {}
            return {
                "content": blocks,
                "client_message_id": meta.get(CLIENT_ID_KEY),
                "turn_id": pos.get("turn_id") or meta.get("original_id"),
                "message_id": getattr(msg, "id", None) or meta.get("original_id"),
            }
    except Exception:
        logger.debug("last_user_content 读取失败", exc_info=True)
    return None


def list_context_user_rounds(
    catalog: Any,
    session_id: str,
    user_id: str,
    channel: str,
    limit: int = 200,
) -> list[dict]:
    """从当前模型 context 列出带 client id 的 user 消息（正序，旧→新）。

    供 slash rewind/regen 选目标：抹除内核 step6 在 context 里按 cid 找截断点，
    目标必须来自 context 而非 transcript 全历史——否则压缩后 transcript 里已被
    压进摘要的历史消息 cid 不在 context 中，抹除必然报"client id 缺失"。

    压缩摘要那条 user（无 cid）自动排除。返回 [{"client_message_id", "text"}, ...]，
    取不到返回 []。
    """
    lease = getattr(catalog, "_lease", None) if catalog is not None else None
    if lease is None:
        return []
    try:
        with lease(session_id=session_id, user_id=user_id, channel=channel,
                   create=False) as handle:
            if handle is None:
                return []
            store = getattr(handle, "store", None)
            conn = getattr(store, "_conn", None) if store is not None else None
            if conn is None:
                return []
            row = conn.execute(
                "SELECT state_json FROM session_runtime WHERE session_id=?",
                (session_id,),
            ).fetchone()
            if row is None or not row["state_json"]:
                return []
            state = json.loads(row["state_json"])
            ctx = state.get("agent", {}).get("state", {}).get("context", [])
            if not isinstance(ctx, list):
                return []
            rounds: list[dict] = []
            for m in ctx:
                if not isinstance(m, dict) or m.get("role") != "user":
                    continue
                meta = m.get("metadata")
                if not isinstance(meta, dict):
                    continue
                cid = meta.get(CLIENT_ID_KEY)
                if not cid:
                    continue  # 压缩摘要那条 user 无 cid，跳过
                text = ""
                content = m.get("content")
                if isinstance(content, list):
                    for b in content:
                        if isinstance(b, dict) and b.get("type") == "text":
                            text += str(b.get("text", ""))
                elif isinstance(content, str):
                    text = content
                rounds.append({"client_message_id": str(cid), "text": text})
            return rounds[-limit:] if limit else rounds
    except Exception:
        logger.debug("list_context_user_rounds 读取失败", exc_info=True)
        return []


def strip_slash_command_prefix(raw: str, name: str) -> str:
    """剥离 slash 命令前缀（SDK 实测把整条 '/noreply xxx' 传给 handler 的 args）。

    供 SDK slash handler 解析参数用；大小写不敏感，兼容有无前导空格。
    """
    text = (raw or "").strip()
    prefix = "/" + name
    if text.lower().startswith(prefix):
        text = text[len(prefix):].lstrip()
    return text


# ── 抹除式历史回退内核（全抹除方案，QwenPaw 2.3.1）──────────────────────
#
# 与 P2 逻辑遮蔽（rewind_or_delete_in_transcript，只造遮蔽 turn 改 UI、不改模型
# context = 掩耳盗铃）的本质区别：抹除式回退从 event_log 物理删除目标 turn 及
# 之后的事实事件 → rebuild_projections 重建全部投影（UI/消息/块/runtime/FTS）
# → 最后用 replace_runtime_state 把 agent.state.context 真截断到目标之前。
# 下次 SESSION_LOAD 读到的 state_json 不再含被抹除轮——模型真的看不到旧回复。
#
# 顺序经副本实验坐实（docs/改进方案-抹除式历史回退.md §四 F1）：
#   删 FK 依赖 → 删 event_log → rebuild → 最后 replace_runtime_state 截断 context。
# 先截断再 rebuild 会被 revision 覆盖（复写）。全部在单个 store._transaction()
# （RLock + BEGIN IMMEDIATE，可重入）内，失败全回滚，禁止部分提交。

# context 中标记 client id 的键（与 CLIENT_ID_KEY 同，宿主 console_turn_state 写入）
_CTX_CLIENT_KEY = CLIENT_ID_KEY

# transcript_blocks.payload_json 清洗白名单（宿主内部字段 delta/index/status/
# object/msg_id 直传 ContentBlock(**b) 会 TypeError，v2.10.2 踩过）
_CONTENT_BLOCK_ALLOWED = {
    "type", "text", "attachment", "id", "name",
    "arguments", "output", "state", "metadata", "attributes",
}


def _truncate_state_fields(state: Dict[str, Any]) -> Dict[str, Any]:
    """抹除后逐字段清理 agent.state。

    - agent.state.summary：**保留**（作者裁定：/compact 驱逐旧上下文后，这是唯一
      完整保留被驱逐上下文的摘要；清空会永久丢失该摘要并引入灾难，不得以
      「防 stale summary 注入模型」为由清空）
    - agent.scroll：清掉指向被抹 turn 的指针让宿主重建，但保留 dict 形态的
      continuation_summary（Scroll 压缩摘要，宿主按 covered_seq 自行校验证据
      是否仍持久，证据失效会自行丢弃；不再一刀切 pop 导致 No Continuation Summary）
    - middle_context.qwenpaw_auto_memory_turn_state：清（按 reply_id 记账的陈旧指针）
    - reply_context.reply_id：清（陈旧 delta 指针）
    context 本身的截断由调用方按 client id 下标完成。
    """
    try:
        inner = state["agent"]["state"]
        mc = inner.get("middle_context")
        if isinstance(mc, dict):
            mc.pop("qwenpaw_auto_memory_turn_state", None)
        rc = inner.get("reply_context")
        if isinstance(rc, dict):
            # reply_id 是必填 str（ReplyContext 有 default_factory=_generate_id），
            # 设 None 会让下次 AgentState.model_validate 抛 string_type 校验错误 →
            # UNKNOWN_AGENT_ERROR。删键让 default_factory 生成新 id（语义：抹除旧
            # 回复后下一回复用新 id，同时断掉 auto_memory 的陈旧指针）。
            rc.pop("reply_id", None)
        agent = state["agent"]
        scroll = agent.get("scroll")
        cs = scroll.get("continuation_summary") if isinstance(scroll, dict) else None
        agent.pop("scroll", None)
        if isinstance(cs, dict):
            agent["scroll"] = {"continuation_summary": cs}
    except (KeyError, TypeError) as e:
        # 禁止静默兜底：state 结构漂移时若只 debug 后返回，scroll 指针与
        # reply_id/auto_memory 陈旧未清，抹除会留下坏指针。显式中止。
        raise ValueError(f"抹除 state 字段清理失败（结构异常）: {e}") from e
    return state


def _split_context_for_erase(
    ctx: list, cut: int, ctx_end: int, include_after: bool,
) -> list:
    """按抹除模式切分模型 context。

    - include_after=True（regen/rewind）：截断到目标之前，ctx[:cut]。
    - include_after=False（delete）：只挖掉目标单轮 [cut, ctx_end)，保留前后轮——
      与 legacy messages[:start]+messages[end:] 语义一致；实测曾因无条件 ctx[:cut]
      把 delete 目标之后的全部轮从 context 砍掉（反向掩耳盗铃），此函数即守门。
    """
    if include_after:
        return list(ctx[:cut])
    return list(ctx[:cut]) + list(ctx[ctx_end:])


def _context_window_min_seq(
    conn: Any, session_id: str, ctx_cid_pos: dict[str, int],
    seq_by_turn: dict[str, int],
) -> int | None:
    """当前 context 真实轮覆盖的最小 transcript turn_seq（压缩边界）。

    context 里的带 cid user 消息反查 transcript_messages 得到所属 turn：
    同一 cid 在 regenerate 时会有多个 turn，宿主按 created_at DESC 取最新，
    故**每 cid 取最大 turn_seq**，再**跨 cid 取最小**作为当前窗口起点。
    若对同 cid 取最小，会把压缩前的旧 regenerate turn 拉进允许范围而越界。
    全部反查不到时返回 None，由调用方保守中止（禁止猜下标）。
    """
    min_seq: int | None = None
    for cid in ctx_cid_pos:
        rows = conn.execute(
            "SELECT DISTINCT turn_id FROM transcript_messages "
            "WHERE session_id=? AND client_message_id=?",
            (session_id, cid),
        ).fetchall()
        cid_seqs = [
            seq_by_turn[str(r["turn_id"])] for r in rows
            if str(r["turn_id"]) in seq_by_turn
        ]
        if cid_seqs:
            cid_seq = max(cid_seqs)
            if min_seq is None or cid_seq < min_seq:
                min_seq = cid_seq
    return min_seq


def _clean_content_blocks(raw_blocks: Any) -> list[Dict[str, Any]]:
    """把 transcript content blocks 清洗成 SDK/前端可直接用的 dict 列表。"""
    blocks: list[Dict[str, Any]] = []
    for block in raw_blocks or []:
        raw = block if isinstance(block, dict) else None
        if raw is None:
            try:
                raw = block.model_dump(mode="json")
            except Exception:
                raw = {"type": "text", "text": str(block)}
        clean = {k: v for k, v in raw.items() if k in _CONTENT_BLOCK_ALLOWED}
        if not clean.get("type"):
            clean["type"] = "text"
        blocks.append(clean)
    return blocks


def _norm_cid(value: Any) -> str:
    """归一化 client_message_id：去空白、剥 client: 前缀（与宿主 turn_id 同域）。"""
    if not isinstance(value, str):
        return ""
    v = value.strip()
    return v[7:] if v.startswith("client:") else v


def _norm_tid(value: Any) -> str:
    """归一化 turn_id：去空白，纯空白视为未提供。"""
    return value.strip() if isinstance(value, str) else ""


def _verify_locator_ownership(
    store: Any, session_id: str, client_message_id: str, turn_id: str,
) -> None:
    """两键同时给出时反查归属一致性；不一致显式抛 ValueError，禁止静默二选一。

    比对的是同一域（transcript_turns.turn_id 与 find_turn_for_message 的返回），
    不用裸字符串比较 cid 与 turn_id（宿主有 client:/delivery_id:/turn_id:/
    regenerate:/turn: 五种形态）。
    """
    if not client_message_id or not turn_id:
        return
    cid_turn = store.find_turn_for_message(
        session_id=session_id, client_message_id=client_message_id,
    )
    if not cid_turn or str(cid_turn) != str(turn_id):
        raise ValueError(
            f"client_message_id 与 turn_id 指向不同回合（{cid_turn} vs {turn_id}），已中止"
        )


async def erase_and_rewind(
    catalog: Any,
    session_id: str,
    user_id: str,
    channel: str,
    *,
    message_id: str = "",
    client_message_id: str = "",
    turn_id: str = "",
    include_after: bool = True,
) -> Dict[str, Any]:
    """物理抹除目标 turn（及可选之后所有 turn）并真回退模型 context。

    全抹除方案统一内核：rewind / regen（include_after=True，抹除目标及之后）、
    delete（include_after=False，只抹除目标单 turn）共用。

    定位优先按宿主公开 API ``find_turn_for_message``（助手消息 id 也能解析到 turn）；
    legacy 老会话的 turn_id 形如 ``legacy:11``，由前端原样上传 ``turn_id`` 兜底，
    复用 step3 的 ``seq_by_turn`` 判存在性。两键同时给出时必须反查归属一致性，
    禁止裸字符串比较（宿主 turn_id 形态有 client:/delivery_id:/turn_id:/regenerate:/turn:）。

    Returns:
        {"success", "erased_turns": [turn_id], "rewound_text": str,
         "rewound_content": [blocks], "error": str|None}
    """
    out: Dict[str, Any] = {
        "success": False, "erased_turns": [], "rewound_text": "",
        "rewound_content": [], "error": None,
    }
    lease = getattr(catalog, "_lease", None) if catalog is not None else None
    if lease is None:
        out["error"] = "catalog 不可用（无 _lease）"
        return out

    try:
        with lease(session_id=session_id, user_id=user_id, channel=channel,
                   create=False) as handle:
            if handle is None:
                out["error"] = "无法获取会话 transcript 句柄（catalog 未登记该会话）"
                return out
            store = getattr(handle, "store", None)
            if store is None:
                out["error"] = "handle 无 store"
                return out

            # 1. 定位目标 turn（助手 msg id 也能定位 → 绕开 409）
            # 两键归一化（去空白、剥 client: 前缀）；两键都给须反查归属一致。
            # turn_id 给定时跳过 find_turn_for_message，存在性由 step3 的
            # seq_by_turn 判定（不在事务外访问 store._conn）。
            cid = _norm_cid(client_message_id)
            tid = _norm_tid(turn_id)
            try:
                _verify_locator_ownership(store, session_id, cid, tid)
            except ValueError as e:
                out["error"] = str(e)
                return out
            if tid:
                target_turn = tid
            else:
                target_turn = store.find_turn_for_message(
                    session_id=session_id,
                    message_id=message_id or None,
                    client_message_id=cid or None,
                )
                if not target_turn:
                    out["error"] = "无法按消息定位 turn（请刷新页面后重试）"
                    return out

            with store._transaction():
                conn = store._conn

                # 2. 无未完成 turn 才允许破坏性操作（作者纪律：真库操作前确认无 running）
                # 终态集合含 turn.excluded（checkpoint restore 会写，transcript.py:1207）
                running = conn.execute(
                    "SELECT count(*) FROM event_log "
                    "WHERE event_type='turn.started' AND turn_id NOT IN "
                    "(SELECT turn_id FROM event_log WHERE event_type IN "
                    "('turn.completed','turn.cancelled','turn.failed','turn.excluded'))"
                ).fetchone()[0]
                if running:
                    out["error"] = f"会话有 {running} 个未完成的回合，请等回复结束后重试"
                    return out

                # 3. 抹除范围：目标及之后（rewind/regen）或仅目标（delete）
                rows = conn.execute(
                    "SELECT turn_id, turn_seq FROM transcript_turns "
                    "WHERE session_id=? ORDER BY turn_seq", (session_id,),
                ).fetchall()
                seq_by_turn = {str(r["turn_id"]): int(r["turn_seq"]) for r in rows}
                target_seq = seq_by_turn.get(str(target_turn))
                if target_seq is None:
                    out["error"] = "目标 turn 不在 transcript_turns 中"
                    return out
                erase_turns = [
                    str(r["turn_id"]) for r in rows
                    if int(r["turn_seq"]) >= target_seq
                    and not str(r["turn_id"]).startswith("mask:")
                ] if include_after else [str(target_turn)]
                if not erase_turns:
                    out["error"] = "抹除范围为空"
                    return out

                # 4. 取目标 user 原文 + client id + content（抹除前，从 transcript 读）
                urow = conn.execute(
                    "SELECT message_id, client_message_id FROM transcript_messages "
                    "WHERE session_id=? AND turn_id=? AND role='user' "
                    "ORDER BY ordinal LIMIT 1", (session_id, str(target_turn)),
                ).fetchone()
                target_cid = str(urow["client_message_id"]) if urow and urow["client_message_id"] else None
                if urow is not None:
                    brows = conn.execute(
                        "SELECT payload_json FROM transcript_blocks "
                        "WHERE session_id=? AND message_id=? ORDER BY ordinal",
                        (session_id, str(urow["message_id"])),
                    ).fetchall()
                    raw_blocks = []
                    for b in brows:
                        pj = b["payload_json"]
                        if isinstance(pj, str):
                            try:
                                pj = json.loads(pj)
                            except Exception:
                                pj = {"type": "text", "text": pj}
                        raw_blocks.append(pj)
                    out["rewound_content"] = _clean_content_blocks(raw_blocks)
                    out["rewound_text"] = "".join(
                        str(b.get("text", "")) for b in out["rewound_content"]
                        if isinstance(b, dict) and b.get("type") == "text"
                    )

                # 5. 读当前 state（事务内 conn，不用 read_runtime_state 的独立 ro 连接）
                srow = conn.execute(
                    "SELECT state_json, context_generation, current_usage_json "
                    "FROM session_runtime WHERE session_id=?", (session_id,),
                ).fetchone()
                if srow is None:
                    out["error"] = "session_runtime 缺失（无法回退 context）"
                    return out
                state = json.loads(srow["state_json"])
                gen = int(srow["context_generation"])
                usage = json.loads(srow["current_usage_json"]) if srow["current_usage_json"] else None

                # 6. 定位 context 截断点：按 user 消息的 client id 找下标。
                #    同 cid 重复时取最后一次出现（对齐官方
                #    console_turn_state.py:104-117，不多删有效历史）。
                ctx = state.get("agent", {}).get("state", {}).get("context", [])
                ctx_cid_pos: dict[str, int] = {}
                for i, m in enumerate(ctx):
                    if not isinstance(m, dict) or m.get("role") != "user":
                        continue
                    meta = m.get("metadata")
                    if isinstance(meta, dict) and isinstance(meta.get(_CTX_CLIENT_KEY), str):
                        ctx_cid_pos[meta[_CTX_CLIENT_KEY]] = i

                # 6a. 显式压缩边界：当前 context 真实轮覆盖的最小 transcript turn_seq。
                #     目标在其之前 = 已被压缩摘出 context 的历史轮（含旧命令气泡），
                #     一律显式中止、零删除，禁止把已压入摘要的历史回退重抹。
                ctx_min_seq = _context_window_min_seq(
                    conn, session_id, ctx_cid_pos, seq_by_turn,
                )
                if ctx_min_seq is None:
                    out["error"] = "无法确定当前上下文压缩边界（context 无带 client id 的真实轮），已中止"
                    return out
                if target_seq < ctx_min_seq:
                    out["error"] = "目标位于当前上下文压缩边界之前，无法回退或删除（对应轮次已压入摘要）"
                    return out

                # 纯 UI / 命令 turn（如 /compact、/compact_str、/history）：user 首条
                # text block 以 / 开头，且 cid 非空、不在 context 中——从不进模型 context。
                first_text = next((
                    b.get("text") for b in out["rewound_content"]
                    if isinstance(b, dict) and b.get("type") == "text"
                    and isinstance(b.get("text"), str)
                ), "")
                is_command_turn = (
                    bool(target_cid)
                    and target_cid not in ctx_cid_pos
                    and first_text.lstrip().startswith("/")
                )
                ui_only_turn = False
                cut = None
                ctx_end = None
                if include_after:
                    # 抹除范围覆盖目标及之后所有 turn：只要其中任一真实轮的 cid
                    # 仍在 context 中，就必须真截断（命令 turn 起点也不得跳过
                    # step10，否则 event 已删而模型仍看被抹真实轮 = 掩耳盗铃）。
                    hits = []
                    for t in erase_turns:
                        u = conn.execute(
                            "SELECT client_message_id FROM transcript_messages "
                            "WHERE session_id=? AND turn_id=? AND role='user' "
                            "ORDER BY ordinal LIMIT 1", (session_id, str(t)),
                        ).fetchone()
                        if u and u["client_message_id"]:
                            pos = ctx_cid_pos.get(str(u["client_message_id"]))
                            if pos is not None:
                                hits.append(pos)
                    if hits:
                        cut = min(hits)
                        ctx_end = len(ctx)
                    else:
                        # 范围内没有任何真实轮在 context：若目标本身是从不进 context 的
                        # 纯展示 / 命令 turn（如末尾的 /compact_str、/history），本就无需
                        # 截断 context，与单轮删除一致只抹 event + rebuild。
                        ui_only_turn = is_command_turn
                else:
                    ui_only_turn = is_command_turn
                    if not ui_only_turn:
                        cut = ctx_cid_pos.get(target_cid) if target_cid else None
                        if cut is None:
                            out["error"] = "无法在模型 context 中定位目标 user 消息（client id 缺失）"
                            return out
                        # delete 的 context 右边界：从目标 user 往后到下一个 user 之前
                        ctx_end = cut + 1
                        while ctx_end < len(ctx) and (
                            not isinstance(ctx[ctx_end], dict) or ctx[ctx_end].get("role") != "user"
                        ):
                            ctx_end += 1
                if not ui_only_turn and cut is None:
                    # 找不到 client id → 显式报错（禁止静默兜底：宁可中止不猜下标）
                    out["error"] = "无法在模型 context 中定位目标 user 消息（client id 缺失）"
                    return out

                # 7. 删 FK 依赖（projection_turn_usage.event_seq → event_log，NO ACTION）
                conn.execute("DELETE FROM projection_turn_usage WHERE session_id=?", (session_id,))
                # 8. 按 turn_id 删目标及之后 event_log 行；保留 session.created 与
                #    runtime.committed（turn_id=NULL 的 runtime 事件不在 IN 集合，天然保留）。
                ph = ",".join("?" for _ in erase_turns)
                conn.execute(
                    f"DELETE FROM event_log WHERE turn_id IN ({ph})", erase_turns,
                )

                # 9. rebuild_projections（从剩余 event 重建 turns/messages/blocks/
                #    runtime/conversation_history+FTS；last runtime.committed revision 定 state）
                from qwenpaw.app.chats.projection_rebuild import rebuild_projections
                rebuild_projections(conn)

                # 10. rebuild 之后截断 context + 清字段 + replace_runtime_state
                #     （副本实验确认：先截断再 rebuild 会被 revision 覆盖）
                #     generation/usage 用 rebuild 后库里的现值（revision 恢复），不用旧快照
                #     纯 UI / 命令 turn 跳过：模型 context 与 state_json 原样保留。
                if not ui_only_turn:
                    after = conn.execute(
                        "SELECT context_generation, current_usage_json "
                        "FROM session_runtime WHERE session_id=?", (session_id,),
                    ).fetchone()
                    final_gen = int(after["context_generation"]) if after else gen
                    final_usage = (
                        json.loads(after["current_usage_json"]) if after and after["current_usage_json"]
                        else usage
                    )
                    state = json.loads(json.dumps(state))  # 深拷贝，避免污染原对象
                    state["agent"]["state"]["context"] = _split_context_for_erase(
                        ctx, cut, ctx_end, include_after,
                    )
                    state = _truncate_state_fields(state)
                    store.replace_runtime_state(
                        session_id=session_id, user_id=user_id, channel=channel,
                        state=state, context_generation=final_gen, current_usage=final_usage,
                    )

            out["erased_turns"] = erase_turns
            out["success"] = True
            return out
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {e}"
        logger.warning("erase_and_rewind 失败: %s", e, exc_info=True)
        return out



# ── 会话静止判据（slash regen 后台 worker 轮询用）─────────────────────────

def session_idle(
    catalog: Any,
    session_id: str,
    user_id: str,
    channel: str,
) -> bool:
    """会话是否静止（无未完成 turn），供 slash regen 后台 worker 轮询。

    判据与 erase_and_rewind 护栏同源（event_log 中 turn.started 且无
    completed/cancelled/failed/excluded 终态的 turn 计数）。差别：这里带
    session 过滤（JOIN transcript_turns）——event_log 表无 session_id 列，
    必须 JOIN turn 表才能把"别的会话正在生成"排除，否则别的会话 running
    会误挡本会话 regen 直到超时。

    只读：不写任何表、不加事务。catalog 不可用/句柄缺失时返回 False（保守
    当作"未静止"，让 worker 继续轮询而非误抹除）。
    """
    lease = getattr(catalog, "_lease", None) if catalog is not None else None
    if lease is None:
        return False
    try:
        with lease(session_id=session_id, user_id=user_id, channel=channel,
                   create=False) as handle:
            if handle is None:
                return False
            store = getattr(handle, "store", None)
            conn = getattr(store, "_conn", None) if store is not None else None
            if conn is None:
                return False
            row = conn.execute(
                "SELECT count(*) AS n FROM event_log e "
                "JOIN transcript_turns t ON t.turn_id = e.turn_id "
                "WHERE e.event_type = 'turn.started' AND t.session_id = ? "
                "AND e.turn_id NOT IN ("
                "SELECT turn_id FROM event_log WHERE event_type IN "
                "('turn.completed','turn.cancelled','turn.failed','turn.excluded')"
                ")",
                (session_id,),
            ).fetchone()
            n = int(row["n"]) if row is not None else 1
            return n == 0
    except Exception:
        logger.debug("session_idle 读取失败", exc_info=True)
        return False


# ── transcript 消息详情（查看消息按钮，新会话无 sessions/*.json）──────────

def get_message_from_transcript(
    catalog: Any,
    session_id: str,
    user_id: str,
    channel: str,
    *,
    client_message_id: str = "",
    turn_id: str = "",
) -> tuple[int | None, Dict[str, Any] | None]:
    """从宿主 transcript 取消息完整 JSON（查看消息按钮）。

    两键归一化（去空白、剥 client: 前缀）后精确匹配：
    - 两键都给：先按宿主 find_turn_for_message 反查归属一致性（与抹除内核同校验），
      再按唯一 turn_id + ordinal==0 取该 turn 首条 user 消息；
    - 仅 cid：顶层 → metadata.metadata 嵌套精确匹配；
    - 仅 turn_id：qwenpaw_transcript_position.turn_id + ordinal==0。
    get_page 按 next_before 翻页（从最新到最旧），上限 1000 页（实测长会话 257 页）；
    耗尽上限显式抛 ValueError（→ 409），不静默伪装 404。多命中返回 (None, None)，
    不猜下标、不吞异常。
    """
    cid = _norm_cid(client_message_id)
    tid = _norm_tid(turn_id)
    if catalog is None or (not cid and not tid):
        return None, None
    if cid and tid:
        lease = getattr(catalog, "_lease", None)
        if lease is None:
            raise ValueError("catalog 不可用（无 _lease），无法校验双键归属")
        with lease(session_id=session_id, user_id=user_id, channel=channel,
                   create=False) as handle:
            store = getattr(handle, "store", None)
            if store is None:
                raise ValueError("handle 无 store，无法校验双键归属")
            _verify_locator_ownership(store, session_id, cid, tid)
    before = None
    seen = 0
    cid_hits: list[tuple[int, Any]] = []
    tid_hits: list[tuple[int, Any]] = []
    for _ in range(1000):  # 防死循环：实测长会话 257 页，留 4 倍余量
        page = catalog.get_page(
            session_id=session_id, user_id=user_id, channel=channel,
            before=before, limit=100,
        )
        if page is None:
            return None, None
        msgs = list(getattr(page, "messages", []) or [])
        if not msgs:
            return None, None
        for j, m in enumerate(msgs):
            meta = getattr(m, "metadata", None) or {}
            if not isinstance(meta, dict):
                continue
            pos = meta.get("qwenpaw_transcript_position")
            pos = pos if isinstance(pos, dict) else {}
            nested = meta.get("metadata")
            nested = nested if isinstance(nested, dict) else {}
            msg_cid = _norm_cid(meta.get(CLIENT_ID_KEY) or nested.get(CLIENT_ID_KEY))
            if cid and msg_cid == cid:
                cid_hits.append((seen + j, m))
            if (tid and pos.get("turn_id") == tid
                    and pos.get("ordinal") == 0):
                tid_hits.append((seen + j, m))
        seen += len(msgs)
        if not getattr(page, "has_more", False):
            break
        before = getattr(page, "next_before", None)
        if before is None:
            break
    else:
        raise ValueError("超出分页查找上限（1000 页），请刷新会话或改用更新的消息")
    hits = tid_hits if (cid and tid) else (cid_hits if cid else tid_hits)
    if len(hits) == 1:
        return hits[0][0], _message_to_dict(hits[0][1])
    return None, None


def _message_to_dict(msg: Any) -> Dict[str, Any]:
    """宿主 Message → 可展示 dict（model_dump(json)；失败回退最小结构）。"""
    try:
        return msg.model_dump(mode="json")
    except Exception:
        meta = getattr(msg, "metadata", None) or {}
        return {
            "id": getattr(msg, "id", None),
            "role": str(getattr(msg, "role", "")),
            "content": getattr(msg, "content", None),
            "metadata": meta,
        }
