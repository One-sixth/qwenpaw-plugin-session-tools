"""会话增强工具插件 — WebUI 按钮 + HTTP API（纯 QwenPaw 2.3.1 SDK 1.2.0）

消息定位键为 client_message_id 或 turn_id（legacy 老会话如 legacy:N），至少一个：
original_id 全面废弃（服务端回填、新消息到达时尚未就绪），legacy JSON 路径整体砍掉。

架构说明：
- 命令用 SDK CommandSpec + CommandResult 注册（slash 为辅助入口，提示用气泡按钮）
- 核心功能（regen/rewind/delete/inspect）全在 HTTP 端点，走 context._api 注册
- 端点接收 client_message_id / turn_id，透传抹除内核 step1：优先 find_turn_for_message，
  turn_id 给定时跳过并按 transcript_turns 定位（两键都给须反查归属一致）
- 抹除内核 erase_and_rewind：单事务内删 event → rebuild → 真截断模型 context
  （无遮蔽/官方契约回退路径）

保留的稳定性设计：
- 主动停止流式输出（方案 B）：破坏性 HTTP 操作入口先经 task_tracker.request_stop
  停止目标会话运行中的生成（幂等、带超时），从时序上保证操作期间会话不再变化；
  slash 命令不做 stop（执行时正处于 agent run 内，自杀风险）
- 点气泡删除 = 删整轮（user + assistant + system 工具链）
- fork 用宿主原生 Turn fork（插件不提供）
- 前端破坏性操作刷新前 purgeMessageCache（清 pending_user_msg 残留）
"""

import asyncio
import logging
import uuid as _uuid
from contextlib import aclosing
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query, Request

from .session_ops import (
    erase_and_rewind,
    get_message_from_transcript,
    list_context_user_rounds,
    resolve_identity,
    session_idle,
    strip_slash_command_prefix,
)

logger = logging.getLogger(__name__)

# slash regen 后端两段式的 stage2 后台任务保活集合（防被 GC 取消）。
# task 完成后自动从集合移除。
_REGEN_STAGE2_TASKS: set = set()

# 已废弃 legacy JSON 路径：老会话已全量迁移到 transcript，
# 定位键为 client_message_id 或 turn_id（legacy 老会话形如 legacy:N）。

# HTTP 路由器
router = APIRouter()


async def _get_workspace(request: Request):
    """获取当前请求对应的 agent Workspace 对象（多 agent 感知）。

    通过 QwenPaw 官方 get_agent_for_request 解析当前 agent：
    优先级依次为 agent_id 参数 → request.state.agent_id → X-Agent-Id header → active agent。
    """
    from qwenpaw.app.agent_context import get_agent_for_request

    return await get_agent_for_request(request)


async def _get_workspace_dir(request: Request) -> Path:
    """获取当前请求对应的 agent 工作区路径（多 agent 感知）。"""
    ws = await _get_workspace(request)
    return Path(ws.workspace_dir).expanduser().resolve()


async def _stop_session_stream(request: Request, session_id: str, channel: str) -> bool:
    """主动停止目标会话运行中的流式输出（方案 B：破坏性操作前无条件调用）。

    复用宿主停止机制：chat_manager.get_chat_id_by_session 反查 chat_id，
    再 task_tracker.request_stop 取消运行中的 run（task.cancel + await 真正停止）。
    await 带 15 秒超时：run 的取消若因 uncancelable 区域长时间挂起，放弃等待
    继续操作（cancel 信号已发出），由 expect_count 校验兜底。
    幂等无害：会话未在运行时返回 False；任何异常均吞掉并返回 False，
    不阻塞后续操作（stop 失败仍有 expect_count 校验兜底）。

    Returns:
        True = 有运行中的任务被停止；False = 未在运行或停止失败/超时。
    """
    try:
        ws = await _get_workspace(request)
        cm = getattr(ws, "chat_manager", None)
        if cm is None:
            return False
        try:
            chat_id = await cm.get_chat_id_by_session(
                session_id=session_id, channel=channel or "console",
            )
        except Exception:
            logger.debug("反查 chat_id 失败，跳过停止（expect_count 兜底）", exc_info=True)
            return False
        if not chat_id:
            return False
        tracker = getattr(ws, "task_tracker", None)
        if tracker is None:
            return False
        try:
            stopped = await asyncio.wait_for(
                tracker.request_stop(chat_id, reason="user"),
                timeout=15,
            )
        except asyncio.TimeoutError:
            logger.warning(
                "停止会话 %s 的 run 超过 15s 未完成，放弃等待继续操作（cancel 信号已发出）",
                session_id,
            )
            return False
        if stopped:
            logger.info("已停止会话 %s 的流式输出（chat_id=%s）", session_id, chat_id)
        return stopped
    except Exception:
        logger.exception("停止会话流式输出失败（忽略，继续操作）")
        return False


async def _resolve_identity(request: Request, session_id: str, user_id: str,
                            channel: str) -> tuple[str, str]:
    """解析会话真实身份（前端 window.current* 已废弃恒兜底，不可信）。"""
    try:
        ws = await _get_workspace(request)
        return await resolve_identity(
            getattr(ws, "chat_manager", None), session_id, user_id, channel,
        )
    except Exception:
        logger.debug("解析真实身份失败，降级用请求参数", exc_info=True)
        return user_id, channel or "console"




# ── HTTP API ─────────────────────────────────────────────

@router.post("/session/{session_id}/rewind")
async def http_rewind(request: Request, session_id: str,
                       user_id: str = Query(...), channel: str = Query(...),
                       client_message_id: str = Query(default=""),
                       turn_id: str = Query(default="")):
    """回退：物理抹除目标及之后所有轮次，返回被回退的用户文本供前端回填。

    唯一路径：transcript 全抹除内核 erase_and_rewind（物理删 event + rebuild
    + 真回退模型 context）。定位键为 client_message_id 或 turn_id（legacy 老会话
    形如 legacy:N），至少一个；抹除内核 step4/5 不变，step6/step10 见 session_ops。
    """
    try:
        client_message_id = client_message_id.strip() if isinstance(client_message_id, str) else ""
        turn_id = turn_id.strip() if isinstance(turn_id, str) else ""
        if not client_message_id and not turn_id:
            raise HTTPException(
                status_code=400,
                detail="缺少定位键（client_message_id 与 turn_id 均为空，该消息无可定位标识）",
            )
        user_id, channel = await _resolve_identity(request, session_id, user_id, channel)
        await _stop_session_stream(request, session_id, channel)

        ws = await _get_workspace(request)
        catalog = getattr(ws, "transcript_store", None)
        result = await erase_and_rewind(
            catalog, session_id, user_id, channel,
            client_message_id=client_message_id, turn_id=turn_id, include_after=True,
        )
        if not result.get("success"):
            raise HTTPException(status_code=409, detail=result.get("error") or "回退失败")
        return {
            "success": True, "deleted": len(result["erased_turns"]),
            "remaining": 0, "rewound_message": result["rewound_text"],
            "erased_turns": result["erased_turns"],
        }
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("回退失败")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/session/{session_id}/regen")
async def http_regen(request: Request, session_id: str,
                      user_id: str = Query(...), channel: str = Query(...),
                      regen_client_id: str = Query(default=""),
                      regen_content: str = Query(default=""),
                      turn_id: str = Query(default="")):
    """重新生成：物理抹除目标及之后轮次并真回退模型 context（全抹除方案）。

    唯一路径：transcript 全抹除内核 erase_and_rewind（物理删 event → rebuild →
    最后 replace_runtime_state 截断 context）。定位键为 regen_client_id 或 turn_id
    （legacy 老会话形如 legacy:N），至少一个。返回 rewound_content 供前端普通重发。
    """
    try:
        regen_client_id = regen_client_id.strip() if isinstance(regen_client_id, str) else ""
        turn_id = turn_id.strip() if isinstance(turn_id, str) else ""
        if not regen_client_id and not turn_id:
            raise HTTPException(
                status_code=400,
                detail="缺少定位键（regen_client_id 与 turn_id 均为空，该消息无可定位标识）",
            )
        # 前端 window.currentUserId/currentChannel 已废弃恒兜底 default/console；
        # 从宿主 ChatSpec 解析真实身份，避免多用户部署下定位与发送打到不同 chat。
        user_id, channel = await _resolve_identity(request, session_id, user_id, channel)

        # 方案 B：破坏性操作前先停止目标会话的流式输出（幂等）
        await _stop_session_stream(request, session_id, channel)

        ws = await _get_workspace(request)
        catalog = getattr(ws, "transcript_store", None)
        result = await erase_and_rewind(
            catalog, session_id, user_id, channel,
            client_message_id=regen_client_id, turn_id=turn_id, include_after=True,
        )
        if not result.get("success"):
            raise HTTPException(
                status_code=409,
                detail=result.get("error") or "重新生成失败：抹除回退出错",
            )
        content = result["rewound_content"]
        # 前端 bubble 自带的 regen_content 优先（用户气泡含完整附件，更可靠）
        if regen_content:
            import json as _json
            try:
                parsed = _json.loads(regen_content)
                if isinstance(parsed, list) and parsed:
                    content = parsed
            except Exception:
                logger.debug("regen_content 解析失败，用 transcript 原文", exc_info=True)
        if not content:
            content = [{"type": "text", "text": result["rewound_text"]}]
        logger.info(
            "regen 全抹除：抹除 %d 个 turn，context 已真回退",
            len(result["erased_turns"]),
        )
        return {
            "success": True, "deleted": len(result["erased_turns"]),
            "rewound_message": result["rewound_text"],
            "rewound_content": content,
            "erased_turns": result["erased_turns"],
            "user_id": user_id, "channel": channel,
        }
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("重新生成失败")
        raise HTTPException(status_code=500, detail=str(e))



@router.delete("/session/{session_id}/message")
async def http_delete_message(request: Request, session_id: str,
                               user_id: str = Query(...), channel: str = Query(...),
                               client_message_id: str = Query(default=""),
                               turn_id: str = Query(default="")):
    """删除消息：物理抹除目标单轮（user+assistant+tools）。

    唯一路径：transcript 全抹除内核 erase_and_rewind（include_after=False）——
    只删目标 turn，从模型 context 挖掉该轮并保留前后轮；纯 UI/命令 turn 不动模型 context。
    定位键为 client_message_id 或 turn_id（legacy 老会话形如 legacy:N），至少一个。
    """
    try:
        client_message_id = client_message_id.strip() if isinstance(client_message_id, str) else ""
        turn_id = turn_id.strip() if isinstance(turn_id, str) else ""
        if not client_message_id and not turn_id:
            raise HTTPException(
                status_code=400,
                detail="缺少定位键（client_message_id 与 turn_id 均为空，该消息无可定位标识）",
            )
        user_id, channel = await _resolve_identity(request, session_id, user_id, channel)
        await _stop_session_stream(request, session_id, channel)

        ws = await _get_workspace(request)
        catalog = getattr(ws, "transcript_store", None)
        result = await erase_and_rewind(
            catalog, session_id, user_id, channel,
            client_message_id=client_message_id, turn_id=turn_id, include_after=False,
        )
        if not result.get("success"):
            raise HTTPException(status_code=409, detail=result.get("error") or "删除失败")
        return {"success": True, "deleted": len(result["erased_turns"]),
                "remaining": 0, "erased_turns": result["erased_turns"]}
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("删除失败")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/session/{session_id}/message")
async def http_get_message(request: Request, session_id: str,
                           user_id: str = Query(...), channel: str = Query(...),
                           client_message_id: str = Query(default=""),
                           turn_id: str = Query(default="")):
    """获取消息详情：按定位键从 transcript 精确查找，返回完整 JSON。

    定位键为 client_message_id 或 turn_id（legacy 老会话形如 legacy:N），至少一个；
    匹配兼容 legacy 嵌套 cid 与 turn_id + ordinal==0（用户首条消息）。
    """
    client_message_id = client_message_id.strip() if isinstance(client_message_id, str) else ""
    turn_id = turn_id.strip() if isinstance(turn_id, str) else ""
    if not client_message_id and not turn_id:
        raise HTTPException(
            status_code=400,
            detail="缺少定位键（client_message_id 与 turn_id 均为空，该消息无可定位标识）",
        )
    try:
        user_id, channel = await _resolve_identity(request, session_id, user_id, channel)
        ws = await _get_workspace(request)
        catalog = getattr(ws, "transcript_store", None)
        idx, msg_dict = get_message_from_transcript(
            catalog, session_id, user_id, channel,
            client_message_id=client_message_id, turn_id=turn_id,
        )
        if msg_dict is None:
            raise HTTPException(status_code=404, detail="未找到消息，请确认消息标识或刷新页面后重试")
        return {"success": True, "index": idx, "message": msg_dict}
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("获取消息失败")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/session/{session_id}/info")
async def http_session_info(request: Request, session_id: str, user_id: str = Query(default="default"),
                            channel: str = Query(default="console")):
    """获取会话信息（从 transcript 统计，无 legacy 路径）。"""
    try:
        user_id, channel = await _resolve_identity(request, session_id, user_id, channel)
        ws = await _get_workspace(request)
        catalog = getattr(ws, "transcript_store", None)

        role_count = {}
        total = 0
        before = None
        if catalog is not None:
            for _ in range(100):  # 最多 100 页
                page = catalog.get_page(
                    session_id=session_id, user_id=user_id, channel=channel,
                    before=before, limit=100,
                )
                if page is None:
                    break
                msgs = list(getattr(page, "messages", []) or [])
                if not msgs:
                    break
                for m in msgs:
                    role = getattr(m, "role", "")
                    if role:
                        role_count[role] = role_count.get(role, 0) + 1
                total += len(msgs)
                if not getattr(page, "has_more", False):
                    break
                before = getattr(page, "next_before", None)
                if before is None:
                    break

        return {"session_id": session_id, "total_messages": total, "role_counts": role_count}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# ── 插件入口 ──────────────────────────────────────────────


async def _sdk_ctx_info(ctx):
    """从 SDK CommandContext 取 (workspace_dir, uid, channel, sid, catalog)。

    不依赖 HTTP Request——用 identity 拿真实身份（支持 wechat/wecom 等非 console 通道），
    workspace_ops 拿 workspace 目录，自建 TranscriptCatalog 复用 P2 helper。
    """
    from qwenpaw.app.chats.transcript_catalog import TranscriptCatalog

    identity = getattr(ctx, "identity", None)
    uid = (getattr(identity, "user_id", "") or "default") if identity else "default"
    channel = (getattr(identity, "channel", "") or "console") if identity else "console"
    sid = (getattr(identity, "session_id", "") or "") if identity else ""
    wd = Path(await ctx.workspace_ops._directory_async())
    catalog = TranscriptCatalog(wd) if wd.exists() else None
    return wd, uid, channel, sid, catalog


def _sdk_reply(text: str):
    """构造 SDK 的 reply CommandResult。"""
    from qwenpaw.plugins.commands import CommandResult
    from qwenpaw.plugins.messages import Message, ContentBlock

    return CommandResult(
        action="reply",
        message=Message(role="assistant", content=(ContentBlock(type="text", text=text),)),
    )



def _make_sdk_rewind():
    async def handler(ctx, args: str):
        try:
            wd, uid, channel, sid, catalog = await _sdk_ctx_info(ctx)
            raw = strip_slash_command_prefix(args, "rewind")
            n = 1
            if raw:
                try:
                    n = max(1, int(raw))
                except ValueError:
                    return _sdk_reply(f"❌ 参数错误：'{raw}' 不是数字")
            # 从当前模型 context 里带 cid 的 user 消息倒数第 n 条 → 抹除它及之后。
            # 必须从 context 选目标（不是 transcript 全历史）：抹除内核按 cid 在
            # context 里找截断点，压缩后 transcript 旧消息的 cid 已不在 context 中。
            rounds = list_context_user_rounds(catalog, sid, uid, channel)
            if not rounds:
                return _sdk_reply(
                    "❌ 当前 context 里没有可回退的 user 消息（可能都已被压缩）"
                )
            if n > len(rounds):
                recent = list(reversed(rounds))[:8]
                lines = [
                    f"    /rewind {i + 1} → {r['text'][:50] or '(无文本)'}"
                    for i, r in enumerate(recent)
                ]
                return _sdk_reply(
                    f"❌ 无法回退 {n} 轮：当前 context 里只有 {len(rounds)} 条可回退的 user 消息"
                    f"（更早的轮次已被上下文压缩，无法精确回退）。\n"
                    f"  可回退轮次（最近优先）：\n" + "\n".join(lines)
                )
            target_cid = rounds[len(rounds) - n]["client_message_id"]
            result = await erase_and_rewind(
                catalog, sid, uid, channel,
                client_message_id=target_cid, include_after=True,
            )
            if not result.get("success"):
                return _sdk_reply(f"❌ 回退失败：{result.get('error')}")
            return _sdk_reply(
                f"⏪ 已回退 {n} 轮（抹除 {len(result['erased_turns'])} 个 turn，context 已回退）"
            )
        except Exception as e:
            logger.exception("/rewind slash 失败")
            return _sdk_reply(f"❌ {e}")
    return handler


async def _regen_push_notice(ws, channel, uid, sid, text: str):
    """尽力把失败提示推到前端（send_text → console 内存推送 store，60s 过期）。

    兜底失败不能再抛，否则会掩盖原始异常。send_text 只发 object=message &
    status=Completed 的限制由 manager 内部处理——这里用的是专门的 send_text
    而非 send_event（后者会把错误文本静默丢弃，见 base.py:2831）。
    """
    try:
        cm = ws.channel_manager if ws is not None else None
        if cm is None:
            logger.warning("regen 失败提示无法发送：channel_manager 不可用")
            return
        await cm.send_text(channel=channel, user_id=uid, session_id=sid, text=text)
    except Exception:
        logger.warning("regen 失败提示发送失败（不掩盖原异常）", exc_info=True)



async def _push_refresh_bubble(ws, sid, uid, channel):
    """发信完成后推一条特殊刷新气泡，前端识别到即整页 reload。

    仿 process-tools / agent-tools 的「通知气泡驱动前端刷新」成熟机制：
    用宿主 resolver 把 session_id 反查成真 chat UUID（前端按 URL 的 chat id
    匹配，不用 session_id 防串会话），写 console_push_store（sticky）。
    气泡格式两行：``[SessionTools刷新]`` 固定前缀 + ``chat_id=<真 UUID>``。

    反查失败不降级用 session_id（静默错数据禁令）：写 ``unknown`` + WARNING，
    前端匹配不上自然略过，绝不误刷。尽力投递，失败不阻断 regen。
    """
    chat_id = "unknown"
    try:
        from qwenpaw.config.utils import load_config
        from qwenpaw.app.chats.resolver import find_chat_matches

        agent_id = getattr(ws, "agent_id", "") or ""
        matches = await find_chat_matches(load_config(), sid, agent_id)
        for m in matches:
            cid = getattr(getattr(m, "chat", None), "id", None)
            if cid:
                chat_id = str(cid)
                break
        else:
            logger.warning(
                "刷新气泡 chat_id 反查无匹配：session=%s agent=%s（写 unknown，前端略过）",
                sid[:40], agent_id,
            )
    except Exception as e:
        logger.warning("刷新气泡 chat_id 反查异常：%s（写 unknown）", type(e).__name__, exc_info=True)
    try:
        from qwenpaw.app.console_push_store import append as push_append

        # 写按会话 channel（stq:<chat_id>），不写真实 sid：各页面只 take 自己
        # 会话的 channel，互不抢（全局单 channel 会被先 take 的非目标页面抢走）。
        # 不碰真实 sid 下其他插件的通知；宿主 UI 按真实 sid 取，也取不到此气泡。
        await push_append(f"stq:{chat_id}", f"[SessionTools刷新]\nchat_id={chat_id}", sticky=True)
    except Exception as e:
        logger.debug("刷新气泡投递失败: %s", e)


def _make_sdk_regen():
    """后端两段式 regen（v2.12.1 修复 slash 卡死）。

    不用 replace_input 在 slash 自己的 turn 里重发——那条 turn 已被
    recorder.start() 写成 turn.started，抹除会把当前 turn 一起抹掉，重发写入
    即抛 transcript turn does not exist。

    改为：handler 只打包命令（含要 regen 的提示词）+ 回 ack；后台 task 轮询
    会话静止（slash reply 后 settle 瞬间完成、会话很快静止）→ 抹除 → 用全新
    client id 起独立请求重新生成。失败走 send_text 可见提示兜底。
    """
    async def handler(ctx, args: str):
        try:
            wd, uid, channel, sid, catalog = await _sdk_ctx_info(ctx)
            # 目标必须来自当前 context（压缩后 transcript 旧消息 cid 已不在 context）
            rounds = list_context_user_rounds(catalog, sid, uid, channel)
            if not rounds:
                return _sdk_reply(
                    "❌ 当前 context 里没有可重新生成的 user 消息（可能都已被压缩）"
                )
            target = rounds[-1]
            target_cid = target["client_message_id"]
            prompt_text = target.get("text", "")

            # 捕获 workspace 裸对象（stage2 时 ctx 已退出，不能用 ctx）；
            # 取法与宿主 plugins/_checkpoints.py:36-38 一致。
            mgr = ctx._plugin._loader.registry.get_workspace_manager()
            ws = await mgr.get_agent(ctx.workspace_id) if mgr else None
            if ws is None:
                return _sdk_reply("❌ 无法取得 workspace，重新生成中止")

            task = asyncio.create_task(
                _regen_stage2(ws, catalog, sid, uid, channel, target_cid, prompt_text)
            )
            _REGEN_STAGE2_TASKS.add(task)
            task.add_done_callback(_REGEN_STAGE2_TASKS.discard)
            return _sdk_reply("🔄 正在 regen…（稍后刷新查看）")
        except Exception as e:
            logger.exception("/regen slash 失败")
            return _sdk_reply(f"❌ {e}")
    return handler


async def _regen_stage2(ws, catalog, sid, uid, channel, target_cid, prompt_text):
    """等会话静止 → 抹除 → 全新 cid 新请求重新生成 → 失败 send_text 兜底。"""
    # 轮询上限：slash turn 的 settle 不跑 LLM、瞬间完成；30s 足够宽裕。
    # 超时后必须给可见提示，绝不让 ack 变成"永远没结果"的静默黑洞。
    max_wait = 30.0
    waited = 0.0
    try:
        while not session_idle(catalog, sid, uid, channel):
            if waited >= max_wait:
                await _regen_push_notice(
                    ws, channel, uid, sid,
                    "❌ 重新生成未执行：会话持续繁忙超时，请稍后重试。",
                )
                logger.warning("regen stage2 等静止超时（%ss）", max_wait)
                return
            await asyncio.sleep(0.5)
            waited += 0.5

        # ack 之后用户可能又发了新消息：新消息的 turn 在 target 之后，会被
        # include_after=True 一并抹掉（不可逆数据丢失）。抹除前复核 target
        # 是否仍是 context 最后一条带 cid 的 user；不是则放弃抹除并提示。
        rounds_now = list_context_user_rounds(catalog, sid, uid, channel)
        if not rounds_now or rounds_now[-1]["client_message_id"] != target_cid:
            logger.warning("regen stage2 放弃：ack 后 context 已变（target 不再是末条 user）")
            await _regen_push_notice(
                ws, channel, uid, sid,
                "❌ 重新生成未执行：期间有其他新消息，为避免误删已取消，请重试。",
            )
            return

        # 抹除目标及之后所有 turn + 真回退 context。
        # session_idle 已确认本会话无 running，正常一次成功；若仍被全局护栏挡
        # （别的会话有 running），沿用有限重试，但绝不无限等。
        result = None
        for _ in range(6):
            result = await erase_and_rewind(
                catalog, sid, uid, channel,
                client_message_id=target_cid, include_after=True,
            )
            if result.get("success"):
                break
            err = str(result.get("error") or "")
            if "未完成" not in err:  # 非护栏错误 → 不再重试
                break
            await asyncio.sleep(0.5)
        if not result or not result.get("success"):
            reason = result and result.get("error") or "未知原因"
            logger.warning("regen stage2 抹除失败: %s", reason)
            await _regen_push_notice(
                ws, channel, uid, sid,
                f"❌ 重新生成失败（回退未完成）：{reason}，请重试。",
            )
            return

        # 用 handler 打包的提示词（原 user 文本）；q2 决策：附件不保真。
        text = prompt_text or (result.get("rewound_text") or "")
        if not text:
            logger.warning("regen stage2 提示词为空，放弃新请求")
            await _regen_push_notice(
                ws, channel, uid, sid,
                "❌ 重新生成失败：未能取到原提示词，请手动重发。",
            )
            return

        # 全新 client id → recorder 建 client:<新cid> 全新 turn，不撞被抹目标。
        # request_context 不带 delivery_id/turn_id/regenerate_from。
        req = {
            "input": [{
                "role": "user",
                "content": [{"type": "text", "text": text}],
                "metadata": {"qwenpaw_client_message_id": _uuid.uuid4().hex},
            }],
            "session_id": sid,
            "user_id": uid,
            "channel": channel,
            "request_context": {"source": "slash_regen"},
        }
        # 完整 drain async generator 才会真正执行请求（回复落盘 transcript，前端刷新可见）
        # 关键：宿主把 Failed/Cancelled 的 AgentResponse 作为 item yield（workspace.py:739），
        # 不抛异常。必须逐项查 status，否则限流/模型报错会被当成成功、静默丢消息。
        from qwenpaw.schemas import AgentResponse, RunStatus
        # 发信后（不管成功/终态失败/抛异常）推一条特殊刷新气泡：前端识别到
        # 立刻整页 reload，让用户看到新回复。用 finally 覆盖所有退出路径。
        try:
            try:
                async with aclosing(ws.stream_query(req)) as stream:
                    async for item in stream:
                        if isinstance(item, AgentResponse) and item.status in (
                            RunStatus.Failed, RunStatus.Cancelled,
                        ):
                            logger.warning("regen stage2 新请求终态失败: %s", item.status)
                            await _regen_push_notice(
                                ws, channel, uid, sid,
                                "❌ 重新生成失败（模型未成功回复）：原消息已删除，请手动重发。",
                            )
                            return
            except Exception as e:
                # 抹除已完成不可逆：原消息已删、新回复没落盘 → 必须给可见提示。
                logger.exception("regen stage2 新请求失败: %s", e)
                await _regen_push_notice(
                    ws, channel, uid, sid,
                    "❌ 重新生成失败：原消息已删除但新回复未生成，请手动重发。",
                )
        finally:
            await _push_refresh_bubble(ws, sid, uid, channel)
    except Exception as e:
        logger.exception("regen stage2 失败: %s", e)
        await _regen_push_notice(
            ws, channel, uid, sid,
            "❌ 重新生成失败，请重试。",
        )


def _make_sdk_noreply():
    async def handler(ctx, args: str):
        text = strip_slash_command_prefix(args, "noreply")
        if not text:
            return _sdk_reply("❌ 请输入内容：/noreply 消息内容")
        try:
            wd, uid, channel, sid, catalog = await _sdk_ctx_info(ctx)
            if catalog is None:
                return _sdk_reply("❌ transcript 不可用")
            # 静默记录：把用户消息写入 transcript（公开 API start/finish turn）
            import uuid as _uuid
            from datetime import datetime, timezone
            from qwenpaw.schemas import Message as StoreMessage, TextContent
            tid = f"noreply:{_uuid.uuid4().hex}"
            now = datetime.now(timezone.utc).isoformat()
            catalog.start_turn(session_id=sid, user_id=uid, channel=channel,
                               turn_id=tid, created_at=now)
            catalog.upsert_message(
                session_id=sid, user_id=uid, channel=channel, turn_id=tid,
                message=StoreMessage(
                    id=_uuid.uuid4().hex, role="user",
                    content=[TextContent(type="text", text=text)],
                ),
                ordinal=0, created_at=now,
            )
            catalog.finish_turn(session_id=sid, user_id=uid, channel=channel,
                                turn_id=tid, status="completed")
            return _sdk_reply("✅ 已静默记录（不触发回复）")
        except Exception as e:
            logger.exception("/noreply slash 失败")
            return _sdk_reply(f"❌ {e}")
    return handler


class Plugin:
    """会话增强工具插件主类。纯 QwenPaw 2.3.1 SDK（1.2.0）实现。"""

    def register(self, context):
        """用 PluginContext 注册到 QwenPaw 2.3.1。

        核心功能（regen/rewind/delete）在 HTTP 端点（console WebUI）+ slash 命令
        （任意通道）双入口，共用 session_ops 的抹除内核 erase_and_rewind / JSON 路径。
        """
        logger.info("注册 Session Tools 插件（SDK 1.2.0）...")
        from qwenpaw.plugins.commands import CommandSpec

        context.register_command(CommandSpec(
            name="rewind", handler=_make_sdk_rewind(),
            help_text="回退 N 轮对话，例如 /rewind 3",
        ))
        context.register_command(CommandSpec(
            name="regen", handler=_make_sdk_regen(),
            help_text="重新生成上一轮回复（非 console 通道也可用）",
        ))
        context.register_command(CommandSpec(
            name="noreply", handler=_make_sdk_noreply(),
            help_text="静默记录消息但不触发回复，例如 /noreply 好的",
        ))
        # SDK context 无公开 register_http_router，走私有 _api（预期 private-import 告警）
        underlying = getattr(context, "_api", context)
        underlying.register_http_router(
            router, prefix="/session-tools", tags=["session-tools"],
        )
        logger.info("✓ Session Tools 插件注册完成（纯 SDK 1.2.0）")


plugin = Plugin()