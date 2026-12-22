/**
 * QwenPaw 会话增强工具 — 前端 UI（QwenPaw 2.x 版本）
 *
 * ★ 消息定位策略（legacy 老会话兼容）：
 *   getLocator(ctx) 返回 {client_message_id, turn_id}，两键至少一个即放行，
 *   后端按 turn_id 兜底定位（如 legacy:N），两键都无才显式中止、不猜下标。
 *   original_id 与 legacy JSON 路径已废弃。
 *
 * 数据来源（getLocator）：
 *   - client_message_id：顶层 qwenpaw_client_message_id → 嵌套 metadata.metadata 内的同名字段
 *     （legacy 迁移消息的统一结构）→ 同消息 turn_id 以 client: 开头时剥前缀
 *   - turn_id：input[0] / output[0].metadata.qwenpaw_transcript_position.turn_id 原样上传
 *   - 两键都无 → 提示"该消息无可定位标识（旧迁移轮次）"
 *
 * 历史方案（已废弃，注释保留供参考）：
 *   - message_id 注入方案：改 envelope.py / utils.py 注入 msg.id → 前端拿不到（已移除）
 *   - 文本+时间+邻居三层匹配：Markdown 渲染不一致、时间格式不匹配（已移除）
 */

(function () {
  "use strict";

  const PLUGIN_NAME = "SessionTools";

  // ── Debug 开关 ─────────────────────────────────────────
  // localStorage.setItem('SessionTools.debug', 'true') 开启探查按钮 🔍📄
  // localStorage.removeItem('SessionTools.debug') 关闭后刷新
  const DEBUG = localStorage.getItem(PLUGIN_NAME + '.debug') === 'true';
  console.log("[" + PLUGIN_NAME + "] debug mode:", DEBUG);

  // ── 跳过确认开关（自动化 / 环境注入用）────────────────────────────
  // 破坏性操作（regen/rewind/delete）默认弹 confirm 二次确认；fork 已下线（v2.8.0）。
  // 若"环境变量"为真则不弹框、直接执行，供自动化测试或受控环境使用。
  // 读取来源（任一为真即生效，按优先级）：
  //   1. window.SESSION_TOOLS_SKIP_CONFIRM        —— 宿主/脚本注入的全局环境变量
  //   2. window.__ENV__.SESSION_TOOLS_SKIP_CONFIRM —— 宿主注入的环境变量对象
  //   3. localStorage SessionTools.skipConfirm   —— 浏览器持久化开关（'true'）
  //   4. URL 参数 ?st_skip_confirm=1             —— 一次性开关（测试最方便）
  function isSkipConfirm() {
    try {
      if (window.SESSION_TOOLS_SKIP_CONFIRM === true ||
          String(window.SESSION_TOOLS_SKIP_CONFIRM).toLowerCase() === "true" ||
          window.SESSION_TOOLS_SKIP_CONFIRM === 1) return true;
      if (window.__ENV__ && window.__ENV__.SESSION_TOOLS_SKIP_CONFIRM) {
        var e = window.__ENV__.SESSION_TOOLS_SKIP_CONFIRM;
        if (e === true || String(e).toLowerCase() === "true" || e === 1) return true;
      }
      if (localStorage.getItem(PLUGIN_NAME + '.skipConfirm') === 'true') return true;
      var q = new URLSearchParams(window.location.search).get('st_skip_confirm');
      if (q === '1' || q === 'true') return true;
    } catch (_) {}
    return false;
  }
  // 确认包装：开关为真时直接放行，否则弹原生 confirm
  function confirmAction(message) {
    return isSkipConfirm() || confirm(message);
  }


  // ── 工具函数 ─────────────────────────────────────────────────────────

  /**
   * 获取 API URL
   * @param {string} path - API 路径
   * @returns {string} 完整的 API URL
   */
  function getApiUrl(path) {
    try {
      if (window.QwenPaw && window.QwenPaw.host && window.QwenPaw.host.getApiUrl) {
        return window.QwenPaw.host.getApiUrl(path);
      }
    } catch (_) {}
    var base = window.location.origin;
    return base + "/api" + path;
  }

  /**
   * 获取 API 认证 token
   * @returns {string} 认证 token
   */
  function getApiToken() {
    try {
      if (window.QwenPaw && window.QwenPaw.host && window.QwenPaw.host.getApiToken) {
        return window.QwenPaw.host.getApiToken();
      }
    } catch (_) {}
    return "";
  }

  /**
   * 获取当前会话 ID
   * @returns {string} 当前会话 ID
   */
  function getSessionId() {
    if (window.QwenPaw && window.QwenPaw.host && window.QwenPaw.host.getCurrentSessionId) {
      return window.QwenPaw.host.getCurrentSessionId() || "";
    }
    return window.currentSessionId || "";
  }

  /**
   * 获取当前用户和会话信息
   * @returns {Object} 包含 user_id 和 channel 的对象
   */
  function getUserSessionInfo() {
    return {
      user_id: window.currentUserId || "default",
      channel: window.currentChannel || "console",
    };
  }

  /**
   * 统一消息定位器：返回 {client_message_id, turn_id}，供后端抹除/查看内核定位。
   *
   * 新会话：顶层 client id 或 turn_id="client:<cid>" 剥前缀，两键同指一轮。
   * legacy 老会话：cid 嵌在 metadata.metadata（嵌套），turn_id 形如 "legacy:11"
   *   原样上传供后端 step1 兜底定位。两键优先从同一条消息对象取，避免跨元素冲突。
   * @returns {{client_message_id: string|null, turn_id: string|null}}
   */
  function _cleanLocatorStr(v) {
    return typeof v === "string" ? (v.trim() || null) : null;
  }

  function getLocator(ctx) {
    var empty = { client_message_id: null, turn_id: null };
    if (!ctx || !ctx.data) return empty;
    var data = ctx.data;
    var sources = [
      data.input && data.input[0],
      data.output && data.output[0],
    ];
    for (var i = 0; i < sources.length; i++) {
      var msg = sources[i];
      if (!msg || typeof msg !== "object") continue;
      var meta = msg.metadata && typeof msg.metadata === "object" ? msg.metadata : null;
      var nested = meta && meta.metadata && typeof meta.metadata === "object" ? meta.metadata : null;
      var pos = meta && meta.qwenpaw_transcript_position &&
                typeof meta.qwenpaw_transcript_position === "object"
        ? meta.qwenpaw_transcript_position : null;
      var cid = _cleanLocatorStr(meta && meta.qwenpaw_client_message_id)
        || _cleanLocatorStr(nested && nested.qwenpaw_client_message_id);
      if (cid && cid.indexOf("client:") === 0) cid = _cleanLocatorStr(cid.slice(7));
      var tid = _cleanLocatorStr(pos && pos.turn_id);
      if (!cid && tid && tid.indexOf("client:") === 0) {
        cid = _cleanLocatorStr(tid.slice(7));  // 新会话：turn_id 前缀带本轮 user client id
      }
      if (cid || tid) return { client_message_id: cid, turn_id: tid };
    }
    return empty;
  }

  /**
   * 用户气泡的 content（v3.0 / P0 新会话回灌用）。
   * 新会话后端无 JSON、也无法可靠按 id 查 transcript，前端直接用气泡自带 content。
   * @returns {Array|null}
   */
  function getRegenContent(ctx) {
    if (!ctx || !ctx.data || !ctx.data.input || !ctx.data.input[0]) return null;
    var content = ctx.data.input[0].content;
    return Array.isArray(content) && content.length > 0 ? content : null;
  }

  /**
   * 清掉宿主破坏性操作后的一切本地残留，防止旧气泡"活过"刷新（v2.5.0）
   *
   * 两个来源：
   * 1. localStorage 的 qwenpaw_pending_user_msg_{chatId}——宿主把发送中的
   *    用户消息持久化在这里，reload 后会恢复成气泡（"回退后消息删不掉、
   *    硬刷新也复活"的真正根因）；按 sessionId + URL chatId 双 key、
   *    localStorage + sessionStorage 双存储清除
   * 2. React 内存消息 store——从 root fiber 遍历找到挂载
   *    clearSessionMessages/setMessages 的 Context value，清当前会话缓存，
   *    让点击后到 reload 前的窗口期旧气泡立即消失（即时反馈）
   *
   * 依赖宿主内部实现，全部 best-effort：失败静默退化，不影响后续刷新。
   */
  function purgeMessageCache(sessionId) {
    try {
      // ① 清 pending 用户消息：新版 QwenPaw 按多个 id（chat id / session id / realId）
      //    分别写 qwenpaw_pending_user_msg_<id>，旧版只清两个 id 会漏，reload 后
      //    漏掉的 key 复活成"不存在的气泡"。改为枚举前缀全量清除。
      //    ⚠️ 绝不碰 qwenpaw_chat_input_draft_*（输入框草稿，需跨刷新保留）与
      //    qwenpaw_pending_new_chat（新会话草稿的 armed 标志）。
      var PENDING_PREFIX = "qwenpaw_pending_user_msg_";
      var stores = [window.localStorage, window.sessionStorage];
      var removed = 0;
      for (var st = 0; st < stores.length; st++) {
        var store = stores[st];
        try {
          var keys = [];
          for (var ki = 0; ki < store.length; ki++) {
            var k = store.key(ki);
            if (k && k.indexOf(PENDING_PREFIX) === 0) keys.push(k);
          }
          for (var kj = 0; kj < keys.length; kj++) {
            store.removeItem(keys[kj]);
            removed++;
          }
        } catch (_) {}
      }

      // ② 清 React 内存消息 store（fiber 树遍历，步数上限防大页面卡顿）
      var rootEl = document.getElementById("root") || document.body.firstElementChild;
      if (!rootEl) return;
      var fiberKey = Object.keys(rootEl).find(function (k) {
        return k.indexOf("__reactContainer") === 0 || k.indexOf("__reactFiber") === 0;
      });
      if (!fiberKey) return;

      var purged = false;
      var seen = 0;
      (function walk(fiber) {
        if (!fiber || seen++ > 8000 || purged) return;
        var props = fiber.memoizedProps;
        if (props && typeof props === "object") {
          var v = props.value;
          if (v && typeof v.clearSessionMessages === "function" &&
              typeof v.setMessages === "function") {
            try {
              v.clearSessionMessages(sessionId || "");
              v.setMessages([]);
              purged = true;
            } catch (_) {}
            return;
          }
        }
        walk(fiber.child);
        var sibling = fiber.sibling;
        while (sibling && !purged) { walk(sibling); sibling = sibling.sibling; }
      })(rootEl[fiberKey]);

      if (DEBUG) console.log("[" + PLUGIN_NAME + "] purgeMessageCache:", purged, "pending cleared:", removed);
    } catch (e) {
      if (DEBUG) console.warn("[" + PLUGIN_NAME + "] purge failed:", e);
    }
  }

  /**
   * 调用后端 API
   * @param {string} method - HTTP 方法
   * @param {string} path - API 路径
   * @param {Object} params - 查询参数
   * @returns {Promise<Object|null>} 响应数据
   */
  async function callApi(method, path, params) {
    var url = getApiUrl(path);
    var queryParts = [];
    if (params) {
      for (var key in params) {
        if (params.hasOwnProperty(key) && params[key] !== undefined && params[key] !== null && params[key] !== "") {
          queryParts.push(encodeURIComponent(key) + "=" + encodeURIComponent(String(params[key])));
        }
      }
    }
    if (queryParts.length > 0) {
      url += "?" + queryParts.join("&");
    }

    try {
      var token = getApiToken();
      var headers = { "Content-Type": "application/json" };
      if (token) {
        headers["Authorization"] = "Bearer " + token;
      }

      // 多 agent 感知：用 host.getSelectedAgentId() 实时读取当前选中 agent。
      // 注意：不能使用 host.fetch —— 它内部会再次拼接 /api 前缀，
      // 与 getApiUrl() 返回的完整 URL 冲突，导致请求 /api/api/... 失败。
      // 因此这里用原生 fetch + 手动设置 X-Agent-Id 请求头。
      var host = null;
      if (window.QwenPaw && window.QwenPaw.host) {
        host = window.QwenPaw.host;
      }
      if (host && typeof host.getSelectedAgentId === "function") {
        var agentId = host.getSelectedAgentId();
        if (agentId) {
          headers["X-Agent-Id"] = agentId;
        }
      }
      var resp = await fetch(url, {
        method: method,
        headers: headers,
      });
      return await resp.json();
    } catch (e) {
      console.error("[" + PLUGIN_NAME + "] API call failed:", e);
      return null;
    }
  }

  /**
   * 显示 Toast 通知
   * @param {string} text - 通知文本
   * @param {string} type - 类型: success/error/info
   */
  function showToast(text, type) {
    type = type || "info";
    try {
      if (window.QwenPaw && window.QwenPaw.host && window.QwenPaw.host.antd && window.QwenPaw.host.antd.message) {
        window.QwenPaw.host.antd.message[type](text);
        return;
      }
    } catch (_) {}
    console.log("[" + PLUGIN_NAME + "] " + type + ": " + text);
  }

  /**
   * 刷新当前页面（延迟 2 秒，让用户看到提示）
   *
   * @param {string} sessionId - 当前会话 ID（传给 purgeMessageCache）
   * @param {boolean} purge - 是否在 reload 前清宿主本地残留（v2.5.0）。
   *   rewind/delete 等破坏性操作传 true（默认）：清 pending_user_msg 与 React
   *   内存消息 store，防旧气泡复活；regen 传 false——regen 后续还有
   *   模拟发送新消息，清缓存会干扰新 run 的流式渲染（fork 已下线）。
   */
  function refreshPage(sessionId, purge) {
    if (purge === undefined) purge = true;
    setTimeout(function () {
      if (purge) {
        try { purgeMessageCache(sessionId || getSessionId()); } catch (_) {}
      }
      window.location.reload();
    }, 2000);
  }

  // ── 按钮创建 ─────────────────────────────────────────────────────────

  /**
   * 创建回退按钮配置（按定位键定位）
   * @returns {Object} ChatActionSpec
   */
  function makeRewindButton() {
    return {
      id: PLUGIN_NAME + ".rewind",
      icon: createIcon("⏪"),
      onClick: function (ctx) {
        if (!ctx || !ctx.data) {
          showToast("ctx.data 为空", "error");
          return;
        }

        var locator = getLocator(ctx);
        if (!locator.client_message_id && !locator.turn_id) {
          showToast("该消息无可定位标识（旧迁移轮次）", "error");
          return;
        }
        if (!confirmAction("确认要回退到该消息（删除之后所有消息）吗？")) return;

        var sessionId = getSessionId();
        if (!sessionId) {
          showToast("无法获取会话 ID", "error");
          return;
        }
        var userInfo = getUserSessionInfo();
        var params = {
          session_id: sessionId,
          user_id: userInfo.user_id,
          channel: userInfo.channel,
          client_message_id: locator.client_message_id || "",
          turn_id: locator.turn_id || "",
        };

        callApi("POST", "/session-tools/session/" + encodeURIComponent(sessionId) + "/rewind", params)
          .then(function (result) {
            if (result && result.success) {
              showToast("⏪ 已回退", "success");
              if (result.rewound_message) {
                // 回填输入框（新版已无 .qwenpaw-sender-content，跟随官方 [class*="sender"] textarea 定位）
                try {
                  var inputEl = document.querySelector('[class*="sender"] textarea');
                  if (inputEl && !inputEl.value) {
                    var setter = Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, "value").set; setter.call(inputEl, result.rewound_message);
                    inputEl.dispatchEvent(new Event("input", { bubbles: true }));
                  }
                } catch (_) {}
              }
              refreshPage(sessionId);
            } else {
              var detail = result ? (result.detail || JSON.stringify(result)) : "未知错误";
              showToast("回退失败: " + detail, "error");
            }
          });
      },
    };
  }

  /**
   * 创建删除按钮配置（按定位键定位）
   * @returns {Object} ChatActionSpec
   */
  function makeDeleteButton() {
    return {
      id: PLUGIN_NAME + ".delete",
      icon: createIcon("🗑"),
      onClick: function (ctx) {
        if (!ctx || !ctx.data) {
          showToast("ctx.data 为空", "error");
          return;
        }

        var locator = getLocator(ctx);
        if (!locator.client_message_id && !locator.turn_id) {
          showToast("该消息无可定位标识（旧迁移轮次）", "error");
          return;
        }
        if (!confirmAction("确认要删除该轮对话（用户消息+助手回复）吗？")) return;

        var sessionId = getSessionId();
        if (!sessionId) {
          showToast("无法获取会话 ID", "error");
          return;
        }
        var userInfo = getUserSessionInfo();
        var params = {
          session_id: sessionId,
          user_id: userInfo.user_id,
          channel: userInfo.channel,
          client_message_id: locator.client_message_id || "",
          turn_id: locator.turn_id || "",
        };

        callApi("DELETE", "/session-tools/session/" + encodeURIComponent(sessionId) + "/message", params)
          .then(function (result) {
            if (result && result.success) {
              showToast("🗑 已删除", "success");
              refreshPage(sessionId);
            } else {
              var detail = result ? (result.detail || JSON.stringify(result)) : "未知错误";
              showToast("删除失败: " + detail, "error");
            }
          });
      },
    };
  }

  /**
   * 创建重新生成按钮 — 用户 / 助手气泡均可用
   * 回退到该用户消息，POST /api/console/chat 原样重发（含附件）
   * @returns {Object} ChatActionSpec
   */
  function makeRegenButton() {
    return {
      id: PLUGIN_NAME + ".regen",
      icon: createIcon("🔄"),
      onClick: function (ctx) {
        if (!ctx || !ctx.data) {
          showToast("ctx.data 为空", "error");
          return;
        }

        var sessionId = getSessionId();
        if (!sessionId) {
          showToast("无法获取会话 ID", "error");
          return;
        }
        var userInfo = getUserSessionInfo();
        var locator = getLocator(ctx);
        if (!locator.client_message_id && !locator.turn_id) {
          showToast("该消息无可定位标识（旧迁移轮次）", "error");
          return;
        }

        if (!confirmAction("确认要重新生成这条消息对应的回复吗？")) return;

        // 带定位键 + 原始 content（含附件）
        var regenContent = getRegenContent(ctx);
        var params = {
          session_id: sessionId,
          user_id: userInfo.user_id,
          channel: userInfo.channel,
          regen_client_id: locator.client_message_id || "",
          turn_id: locator.turn_id || "",
        };
        if (regenContent) {
          params.regen_content = JSON.stringify(regenContent);
        }

        callApi("POST", "/session-tools/session/" + encodeURIComponent(sessionId) + "/regen", params).then(function (result) {
          if (result && result.success) {
            showToast("🔄 已回退，正在重新发送...", "success");
            // QwenPaw 2.3+ 前端已无 qwenpaw-sender-input / qwenpaw-sender-actions-btn
            // 类名，DOM 回填 + 模拟点击方案整体失效。改走官方 HTTP API 直接发送：
            // 既绕开不稳定的聊天窗按钮定位，又能把完整 content（含附件）原样回灌。
            var content = result.rewound_content;
            if (!Array.isArray(content) || content.length === 0) {
              // 新会话后端可能取不到 content，用前端气泡自带的 content（v3.0 / P0）
              if (regenContent) {
                content = regenContent;
              } else {
                content = [{ type: "text", text: result.rewound_message || "" }];
              }
            }
            // 全抹除方案：后端已物理抹除目标及之后轮次并真回退模型 context，
            // 这里普通重发原 user content，新回复追加为最新轮（无官方遮蔽契约）。
            var sendBody = {
              session_id: sessionId,
              // 用后端从 ChatSpec 解析并验证过的真实身份；不再依赖已废弃的
              // window.currentUserId/currentChannel（多用户部署会发错 chat）。
              user_id: result.user_id || userInfo.user_id,
              channel: result.channel || userInfo.channel || "console",
              // 带 client_message_id，宿主 stamp_console_turn 才会写 turn_state，
              // 否则 regen 出的消息缺回合状态（与网页发送路径对齐）
              input: [{ role: "user", content: content,
                        metadata: { qwenpaw_client_message_id:
                          (window.crypto && crypto.randomUUID)
                            ? crypto.randomUUID()
                            : String(Date.now()) } }],
              stream: true,
            };
            var sendHeaders = { "Content-Type": "application/json" };
            var token = getApiToken();
            if (token) sendHeaders["Authorization"] = "Bearer " + token;
            var host = window.QwenPaw && window.QwenPaw.host;
            if (host && typeof host.getSelectedAgentId === "function") {
              var agentId = host.getSelectedAgentId();
              if (agentId) sendHeaders["X-Agent-Id"] = agentId;
            }
            fetch(getApiUrl("/console/chat"), {
              method: "POST",
              headers: sendHeaders,
              body: JSON.stringify(sendBody),
            }).then(function (resp) {
              // HTTP 4xx/5xx 不会让 fetch reject——必须显式查状态，
              // 全抹除下旧轮已被物理删除，发送失败需提示刷新重试。
              if (!resp.ok) {
                showToast("重新生成失败：发送返回 " + resp.status +
                  "（旧轮已抹除，请刷新后重试）", "error");
              }
            }).catch(function (e) {
              console.error("[" + PLUGIN_NAME + "] regen send failed:", e);
              showToast("重新发送失败: " + e, "error");
            });
            setTimeout(function () { refreshPage(sessionId, false); }, 1500);
          } else {
            var detail = result ? (result.detail || JSON.stringify(result)) : "未知错误";
            showToast("重新生成失败: " + detail, "error");
          }
        });
      },
    };
  }

  /**
   * 创建检查按钮 — 按定位键查找消息并展示完整 JSON
   * @returns {Object} ChatActionSpec
   */
  function makeInspectButton() {
    return {
      id: PLUGIN_NAME + ".inspect",
      icon: createIcon("📄"),
      onClick: function (ctx) {
        if (!ctx || !ctx.data) {
          showToast("ctx.data 为空", "error");
          return;
        }

        var sessionId = getSessionId();
        if (!sessionId) {
          showToast("无法获取会话 ID", "error");
          return;
        }
        var userInfo = getUserSessionInfo();
        var locator = getLocator(ctx);
        if (!locator.client_message_id && !locator.turn_id) {
          showToast("该消息无可定位标识（旧迁移轮次）", "error");
          return;
        }
        var params = {
          session_id: sessionId,
          user_id: userInfo.user_id,
          channel: userInfo.channel,
          client_message_id: locator.client_message_id || "",
          turn_id: locator.turn_id || "",
        };

        callApi("GET", "/session-tools/session/" + encodeURIComponent(sessionId) + "/message", params).then(function (result) {
          if (result && result.success) {
            var msgStr = JSON.stringify(result.message, null, 2);
            // 打开新页签展示
            try {
              var win = window.open('', '_blank');
              if (win) {
                win.document.write('<!DOCTYPE html><html><head><meta charset="utf-8"><title>📄 消息 JSON</title>');
                win.document.write('<style>');
                win.document.write('body{background:#1a1a2e;color:#e0e0e0;font-family:Consolas,monospace;font-size:13px;line-height:1.6;padding:24px;margin:0;}');
                win.document.write('pre{white-space:pre-wrap;word-break:break-all;margin:0;}');
                win.document.write('h2{color:#ffd700;margin-top:0;}');
                win.document.write('.meta{color:#888;font-size:12px;margin-bottom:16px;}');
                win.document.write('</style></head><body>');
                win.document.write('<h2>📄 消息 JSON</h2>');
                win.document.write('<div class="meta">index: ' + result.index + '</div>');
                win.document.write('<hr style="border-color:#444">');
                win.document.write('<pre>' + escapeHtml(msgStr) + '</pre>');
                win.document.write('</body></html>');
                win.document.close();
                return;
              }
            } catch (_) {}
            // 兜底
            console.log('[' + PLUGIN_NAME + '] message JSON:', msgStr);
            alert('消息 JSON 已打印到控制台');
          } else {
            var detail = result ? (result.detail || JSON.stringify(result)) : "未知错误";
            showToast("获取消息失败: " + detail, "error");
          }
        });
      },
    };
  }

  /**
   * 深度探测 ctx.data：展开所有 key，把对象/数组序列化展示
   */
  function deepProbe(data) {
    if (!data || typeof data !== 'object') return { value: String(data) };
    var result = {};
    var seen = new WeakSet();
    (function walk(obj, prefix) {
      if (!obj || typeof obj !== 'object') { result[prefix] = String(obj); return; }
      if (seen.has(obj)) { result[prefix] = '[Circular]'; return; }
      seen.add(obj);
      var keys = Object.keys(obj);
      for (var i = 0; i < keys.length; i++) {
        var k = keys[i];
        var v = obj[k];
        var fullKey = prefix ? prefix + '.' + k : k;
        if (v === null) {
          result[fullKey] = 'null';
        } else if (Array.isArray(v)) {
          result[fullKey] = 'Array[' + v.length + ']';
          if (v.length > 0 && typeof v[0] === 'object' && v[0] !== null) {
            walk(v[0], fullKey + '[0]');
          } else if (v.length > 0) {
            result[fullKey + '[0]'] = String(v[0]);
          }
        } else if (typeof v === 'object') {
          result[fullKey] = typeof v;
          walk(v, fullKey);
        } else {
          result[fullKey] = String(v);
        }
      }
    })(data, '');
    return result;
  }

  /**
   * 创建调试按钮 — 显示完整 ctx.data
   * @returns {Object} ChatActionSpec
   */
  function makeDebugButton() {
    return {
      id: PLUGIN_NAME + ".debug",
      icon: createIcon("🔍"),
      onClick: function (ctx) {
        if (!ctx || !ctx.data) {
          showToast("ctx.data 为空", "error");
          return;
        }

        // 展平探测
        var flat = deepProbe(ctx.data);
        var lines = [];
        var keys = Object.keys(flat);
        for (var i = 0; i < keys.length; i++) {
          var k = keys[i];
          var label = k ? k : '(data)';
          lines.push(label + ' => ' + flat[k]);
        }
        var detail = lines.join('\n');

        // 打开新页签显示完整结果
        try {
          var win = window.open('', '_blank');
          if (win) {
            win.document.write('<!DOCTYPE html><html><head><meta charset="utf-8"><title>🔍 ctx.data 探测结果</title>');
            win.document.write('<style>');
            win.document.write('body{background:#1a1a2e;color:#e0e0e0;font-family:Consolas,monospace;font-size:13px;line-height:1.6;padding:24px;margin:0;}');
            win.document.write('pre{white-space:pre-wrap;word-break:break-all;margin:0;}');
            win.document.write('h2{color:#ffd700;margin-top:0;}');
            win.document.write('.key{color:#7ec8e3;}.sep{color:#888;}.val{color:#a8d8a8;}');
            win.document.write('</style></head><body>');
            win.document.write('<h2>🔍 ctx.data 探测结果</h2><hr style="border-color:#444">');
            win.document.write('<pre>');
            for (var j = 0; j < keys.length; j++) {
              var k2 = keys[j];
              var label2 = k2 ? k2 : '(data)';
              win.document.write('<span class="key">' + escapeHtml(label2) + '</span><span class="sep"> => </span><span class="val">' + escapeHtml(flat[k2]) + '</span>\n');
            }
            win.document.write('</pre>');
            win.document.write('</body></html>');
            win.document.close();
            return;
          }
        } catch (_) {}

        // 兜底：新窗口被拦截，退回到 console + alert
        console.log('[' + PLUGIN_NAME + '] ctx.data probe:', JSON.stringify(flat, null, 2));
        alert(detail);
      },
    };
  }

  /**
   * 转义 HTML 特殊字符，防止注入
   * @param {string} str - 原始字符串
   * @returns {string} 转义后的字符串
   */
  function escapeHtml(str) {
    var div = document.createElement('div');
    div.appendChild(document.createTextNode(str));
    return div.innerHTML;
  }

  /**
   * 创建图标元素 — 使用 React.createElement 生成 ReactElement
   * @param {string} emoji - 图标 emoji
   * @returns {React.ReactElement}
   */
  function createIcon(emoji) {
    var React = window.QwenPaw && window.QwenPaw.host && window.QwenPaw.host.React;
    if (React) {
      return React.createElement('span', {
        style: { fontSize: '14px', lineHeight: '1', cursor: 'pointer' }
      }, emoji);
    }
    // 兜底（不应走到这里）
    var span = document.createElement("span");
    span.textContent = emoji;
    span.style.fontSize = "14px";
    span.style.lineHeight = "1";
    span.style.cursor = "pointer";
    return span;
  }

  // ── 注册按钮 ─────────────────────────────────────────────────────────

  function registerButtons() {
    var chat = window.QwenPaw && window.QwenPaw.chat;
    if (!chat || !chat.requestActions) {
      console.warn("[" + PLUGIN_NAME + "] QwenPaw chat API not ready, retrying...");
      setTimeout(registerButtons, 500);
      return;
    }

    try {
      // 用户消息气泡按钮：🔄 ⏪ 🍴
      // regen 对用户气泡同样有效：后端从该用户消息位置往前找，命中的就是它自己，
      // 回灌其文本+完整附件后重新生成（与助手气泡走同一端点）。
      chat.requestActions.add(PLUGIN_NAME, makeRegenButton());
      chat.requestActions.add(PLUGIN_NAME, makeRewindButton());
      if (DEBUG) {
        chat.requestActions.add(PLUGIN_NAME, makeDebugButton());
        chat.requestActions.add(PLUGIN_NAME, makeInspectButton());
      }
      // 助手消息气泡按钮：🗑 🔄 ⏪ 🍴
      chat.actions.add(PLUGIN_NAME, makeDeleteButton());
      chat.actions.add(PLUGIN_NAME, makeRegenButton());
      chat.actions.add(PLUGIN_NAME, makeRewindButton());
      if (DEBUG) {
        chat.actions.add(PLUGIN_NAME, makeDebugButton());
        chat.actions.add(PLUGIN_NAME, makeInspectButton());
      }
      console.log("[" + PLUGIN_NAME + "] 按钮注册完成" + (DEBUG ? " (debug 模式)" : ""));
    } catch (e) {
      console.error("[" + PLUGIN_NAME + "] 注册按钮失败:", e);
    }
  }

  // ── 初始化 ───────────────────────────────────────────────────────────

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", registerButtons);
  } else {
    registerButtons();
  }

  // ====================================================================
  // 以下是被 client id 方案替代的旧版文本匹配代码
  // 全部注释保留，方便以后参考
  // ====================================================================
  /*
  const NEIGHBOR_COUNT = 2;

  function extractBubbleInfo(bubbleEl) {
    // ... 从 DOM 提取文本、时间、role
  }

  function collectBubbleAndNeighbors() {
    // ... 收集当前气泡 + 前后邻居信息
  }

  function buildApiParams(info, sessionId, userInfo) {
    // ... 构建包含文本、时间、邻居的 API 参数
  }
  */



  // ====================================================================
  // slash /regen 发信完成后自动刷新（气泡驱动，仿 process-tools / agent-tools）
  // 后端 stage2 发信后推一条 [SessionTools刷新]\nchat_id=<UUID> sticky 气泡；
  // 本探针 5s 对按会话 channel 做消费型 take（读走即删，天然幂等），识别到命中当前会话的气泡即整页 reload。
  // 与 process-tools([进程通知]/qpt)、agent-tools([Agent会话通知]/qat) 标识全分开。
  // ====================================================================
  (function () {
    "use strict";
    var PREFIX = "[SessionTools刷新]\n"; // 专用头部：只认 regen 通知，其他通知静默忽略
    var CHANNEL_PREFIX = "stq:"; // 按会话 channel（后端 stq:<chat_id>，各页面只 take 自己会话的）
    var CHAT_ID_RE = /^chat_id=([0-9a-zA-Z_-]+)$/;
    var PROBE_MS = 5000; // 5s 扫一次，减少请求量；通知超时 60s，5s 远小于它不会过期
    var TAG = "[session-tools/auto-refresh]";
    var reloadTriggered = false; // 显式单次闸：reload 是异步导航，防并发流程重复导航

    if (window.__stAutoRefreshInstalled) return;
    window.__stAutoRefreshInstalled = true;

    function getHeader() {
      var v = "";
      try {
        if (window.QwenPaw && window.QwenPaw.host && window.QwenPaw.host.getApiToken) {
          v = window.QwenPaw.host.getApiToken();
        }
      } catch (_) {}
      var h = {};
      if (v) h["Authorization"] = "Bearer " + v;
      return h;
    }
    function getApiUrl(path) {
      try {
        if (window.QwenPaw && window.QwenPaw.host && window.QwenPaw.host.getApiUrl) {
          return window.QwenPaw.host.getApiUrl(path);
        }
      } catch (_) {}
      return window.location.origin + "/api" + path;
    }
    function chatIdFromUrl() {
      var m = (location.pathname || "").match(/^\/chat\/([0-9a-zA-Z_-]+)/);
      return m ? m[1] : null;
    }

    // 消费型探针（作者最终定稿）：只对当前会话 channel stq:<chat_id> 做 take
    // 消费（读走即从 store 移除），各页面只取自己会话的、互不抢。
    // - 只认 [SessionTools刷新] 头部，其他插件通知在真实 sid 下、本探针不读；
    // - 逐条判断尾行 chat_id 命中当前会话才 reload（take 已锁定该会话）；
    // - 读走即消费 → 无需 sessionStorage 去重，天然幂等，无循环刷新。
    async function probeOnce() {
      if (document.hidden) return; // 页面在后台 → 暂停轮询消费（不发请求、不取通知）
      var urlChat = chatIdFromUrl();
      if (!urlChat) return; // 不在 /chat/<id> 页，不探针
      try {
        // take 当前会话 channel（读走即移除）
        var channel = CHANNEL_PREFIX + encodeURIComponent(urlChat);
        var resp = await fetch(getApiUrl("/console/push-messages?session_id=" + channel),
                               { headers: getHeader() });
        if (!resp.ok) return;
        var data = await resp.json();
        var msgs = data.messages || [];
        for (var i = 0; i < msgs.length; i++) {
          var m = msgs[i];
          var text = m && m.text || "";
          if (text.indexOf(PREFIX) !== 0) continue; // 非专用头部 → 静默忽略（已消费）
          var lines = text.split("\n");
          var match = CHAT_ID_RE.exec(lines[lines.length - 1] || "");
          if (!match) continue; // tail 非 chat_id=xxx → 静默丢掉（已消费）
          if (match[1] !== urlChat) continue; // 非当前会话 → 静默丢掉（已消费）
          if (chatIdFromUrl() !== urlChat) return; // reload 前复核 URL 未切会话
          if (reloadTriggered) return; // 单次闸：已有 reload 在途
          reloadTriggered = true;
          console.info(TAG, "regen 完成，刷新：", urlChat);
          location.reload();
          return;
        }
      } catch (e) {
        // 探针静默：不影响宿主行为
      }
    }

    setInterval(probeOnce, PROBE_MS);
    probeOnce();
    // 回到前台立刻补一次消费：后台期间堆积的通知不用等下一个 5s 周期；
    // 超过 60s 的通知已被宿主 store 超时清除，此时补一次也取不到（合理）。
    document.addEventListener("visibilitychange", function () {
      if (!document.hidden) probeOnce();
    });
  })();

})();