/**
 * QwenPaw 会话增强工具 — 前端 UI（QwenPaw 2.x 版本）
 *
 * ★ 消息定位策略（2026-08-14 增强 / 2026-11-10 v2.5.0 / 2026-11-11 v2.5.3 更新）：
 *   优先使用 original_id（精确 UUID 匹配），不可用时回退到 created_at
 *   按角色定位（role 由 getBubbleRole 从 ctx.data 判断）：
 *   - assistant：区间匹配（created_at ~ completed_at 自适应区间，v2.5.3）；
 *     completed_at 缺失或为空直接报错提示开发者（正常情况下必存在）
 *   - user：渐进窗口匹配（±1s → ±2s → ±3s，每层先按气泡 role 过滤再判定）
 *
 * 数据来源：
 *   - 用户气泡：ctx.data.input[0].metadata.original_id → session 文件 msg.id
 *   - 助手气泡：ctx.data.output[0].metadata.original_id → session 文件 msg.id
 *   - 兜底：ctx.data.created_at → find_message_by_created_at()
 *     （assistant 额外携带 ctx.data.completed_at 做区间终点）
 *   - 死区拦截（v2.5.4）：created_at 为 0（流式中刷新、消息未持久化）→
 *     直接提示等待刷新，不发后端请求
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
   * 从 ctx.data 中提取 original_id（消息 UUID，对应 session 文件 msg.id）
   *
   * 用户气泡：ctx.data.input[0].metadata.original_id
   * 助手气泡：ctx.data.output[0].metadata.original_id
   *
   * 优先使用 original_id 精确匹配，不可用时由调用方回退到 created_at。
   *
   * @param {Object} ctx - onClick 的上下文对象
   * @returns {string|null} original_id 或 null
   */
  function getOriginalId(ctx) {
    if (!ctx || !ctx.data) return null;
    var data = ctx.data;
    // 用户气泡：input[0].metadata.original_id
    if (data.input && data.input[0] && data.input[0].metadata) {
      var oid = data.input[0].metadata.original_id;
      if (oid) return oid;
    }
    // 助手气泡：output[0].metadata.original_id
    if (data.output && data.output[0] && data.output[0].metadata) {
      var oid = data.output[0].metadata.original_id;
      if (oid) return oid;
    }
    return null;
  }

  /**
   * 从 ctx.data 判断气泡角色（v2.5.0）
   *
   * 用户气泡含 input[0]，助手气泡含 output[0]。
   * 该 role 传给后端做 created_at 渐进窗口匹配的角色过滤——
   * 同一轮的 user/assistant 消息时间可能只差 1~3 秒，不筛角色会撞车 409。
   *
   * @param {Object} ctx - onClick 的上下文对象
   * @returns {string} "user" / "assistant"，判断不了返回 ""
   */
  function getBubbleRole(ctx) {
    if (!ctx || !ctx.data) return "";
    if (ctx.data.input && ctx.data.input.length > 0 && ctx.data.input[0]) return "user";
    if (ctx.data.output && ctx.data.output.length > 0 && ctx.data.output[0]) return "assistant";
    return "";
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
   *   内存消息 store，防旧气泡复活；fork/regen 传 false——regen 后续还有
   *   模拟发送新消息，清缓存会干扰新 run 的流式渲染。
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
   * 创建回退按钮配置
   * ★ 使用 ctx.data.created_at 定位消息 ★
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

        var createdAt = ctx.data.created_at;
        if (createdAt === undefined || createdAt === null) {
          showToast("ctx.data.created_at 不存在", "error");
          return;
        }
        // v2.5.4：流式中刷新页面，气泡可能既无 original_id 且 created_at=0
        // （消息尚未持久化）——任何定位方式都无效，直接提示等待，不发后端请求
        if (Number(createdAt) === 0) {
          showToast("找不到消息：agent 正在流式输出，请等回复完成后刷新网页再试", "error");
          return;
        }

        if (!confirm("确认要回退到该消息（删除之后所有消息）吗？")) return;

        var sessionId = getSessionId();
        if (!sessionId) {
          showToast("无法获取会话 ID", "error");
          return;
        }
        var userInfo = getUserSessionInfo();
        var originalId = getOriginalId(ctx);
        var role = getBubbleRole(ctx);
        var params = {
          session_id: sessionId,
          user_id: userInfo.user_id,
          channel: userInfo.channel,
          created_at: String(createdAt),
          role: role,
        };
        // v2.5.3：assistant 刷新前（无 original_id）走区间匹配，completed_at 必填
        if (role === "assistant" && !originalId) {
          var completedAt = ctx.data.completed_at;
          if (completedAt === undefined || completedAt === null ||
              String(completedAt).trim() === "") {
            showToast("completed_at 缺失：官方可能修改了消息结构，请联系开发者检查", "error");
            return;
          }
          params.completed_at = String(completedAt);
        }
        if (originalId) {
          params.original_id = originalId;
        }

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
   * 创建分叉按钮配置
   * ★ 使用 ctx.data.created_at 定位消息 ★
   * @returns {Object} ChatActionSpec
   */
  function makeForkButton() {
    return {
      id: PLUGIN_NAME + ".fork",
      icon: createIcon("🍴"),
      onClick: function (ctx) {
        if (!ctx || !ctx.data) {
          showToast("ctx.data 为空", "error");
          return;
        }

        var createdAt = ctx.data.created_at;
        if (createdAt === undefined || createdAt === null) {
          showToast("ctx.data.created_at 不存在", "error");
          return;
        }
        // v2.5.4：流式中刷新页面，气泡可能既无 original_id 且 created_at=0
        // （消息尚未持久化）——任何定位方式都无效，直接提示等待，不发后端请求
        if (Number(createdAt) === 0) {
          showToast("找不到消息：agent 正在流式输出，请等回复完成后刷新网页再试", "error");
          return;
        }

        if (!confirm("确认要从此处分叉新会话吗？")) return;

        var sessionId = getSessionId();
        if (!sessionId) {
          showToast("无法获取会话 ID", "error");
          return;
        }
        var userInfo = getUserSessionInfo();
        var originalId = getOriginalId(ctx);
        var role = getBubbleRole(ctx);
        var params = {
          session_id: sessionId,
          user_id: userInfo.user_id,
          channel: userInfo.channel,
          created_at: String(createdAt),
          role: role,
        };
        // v2.5.3：assistant 刷新前（无 original_id）走区间匹配，completed_at 必填
        if (role === "assistant" && !originalId) {
          var completedAt = ctx.data.completed_at;
          if (completedAt === undefined || completedAt === null ||
              String(completedAt).trim() === "") {
            showToast("completed_at 缺失：官方可能修改了消息结构，请联系开发者检查", "error");
            return;
          }
          params.completed_at = String(completedAt);
        }
        if (originalId) {
          params.original_id = originalId;
        }

        callApi("POST", "/session-tools/session/" + encodeURIComponent(sessionId) + "/fork", params)
          .then(function (result) {
            if (result && result.success) {
              var name = result.session_name || "新会话";
              showToast("🍴 已分叉: " + name + "，2秒后刷新", "success");
              refreshPage(sessionId, false);
            } else {
              var detail = result ? (result.detail || JSON.stringify(result)) : "未知错误";
              showToast("分叉失败: " + detail, "error");
            }
          });
      },
    };
  }

  /**
   * 创建删除按钮配置
   * ★ 使用 ctx.data.created_at 定位消息 ★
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

        var createdAt = ctx.data.created_at;
        if (createdAt === undefined || createdAt === null) {
          showToast("ctx.data.created_at 不存在", "error");
          return;
        }
        // v2.5.4：流式中刷新页面，气泡可能既无 original_id 且 created_at=0
        // （消息尚未持久化）——任何定位方式都无效，直接提示等待，不发后端请求
        if (Number(createdAt) === 0) {
          showToast("找不到消息：agent 正在流式输出，请等回复完成后刷新网页再试", "error");
          return;
        }

        if (!confirm("确认要删除该轮对话（用户消息+助手回复）吗？")) return;

        var sessionId = getSessionId();
        if (!sessionId) {
          showToast("无法获取会话 ID", "error");
          return;
        }
        var userInfo = getUserSessionInfo();
        var originalId = getOriginalId(ctx);
        var role = getBubbleRole(ctx);
        var params = {
          session_id: sessionId,
          user_id: userInfo.user_id,
          channel: userInfo.channel,
          created_at: String(createdAt),
          role: role,
        };
        // v2.5.3：assistant 刷新前（无 original_id）走区间匹配，completed_at 必填
        if (role === "assistant" && !originalId) {
          var completedAt = ctx.data.completed_at;
          if (completedAt === undefined || completedAt === null ||
              String(completedAt).trim() === "") {
            showToast("completed_at 缺失：官方可能修改了消息结构，请联系开发者检查", "error");
            return;
          }
          params.completed_at = String(completedAt);
        }
        if (originalId) {
          params.original_id = originalId;
        }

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

        var createdAt = ctx.data.created_at;
        if (createdAt === undefined || createdAt === null) {
          showToast("ctx.data.created_at 不存在", "error");
          return;
        }
        // v2.5.4：流式中刷新页面，气泡可能既无 original_id 且 created_at=0
        // （消息尚未持久化）——任何定位方式都无效，直接提示等待，不发后端请求
        if (Number(createdAt) === 0) {
          showToast("找不到消息：agent 正在流式输出，请等回复完成后刷新网页再试", "error");
          return;
        }

        var sessionId = getSessionId();
        if (!sessionId) {
          showToast("无法获取会话 ID", "error");
          return;
        }
        var userInfo = getUserSessionInfo();
        var originalId = getOriginalId(ctx);

        if (!confirm("确认要重新生成这条消息对应的回复吗？")) return;

        var role = getBubbleRole(ctx);
        var params = {
          session_id: sessionId,
          user_id: userInfo.user_id,
          channel: userInfo.channel,
          created_at: String(createdAt),
          role: role,
        };
        // v2.5.3：assistant 刷新前（无 original_id）走区间匹配，completed_at 必填
        if (role === "assistant" && !originalId) {
          var completedAt = ctx.data.completed_at;
          if (completedAt === undefined || completedAt === null ||
              String(completedAt).trim() === "") {
            showToast("completed_at 缺失：官方可能修改了消息结构，请联系开发者检查", "error");
            return;
          }
          params.completed_at = String(completedAt);
        }
        if (originalId) {
          params.original_id = originalId;
        }

        callApi("POST", "/session-tools/session/" + encodeURIComponent(sessionId) + "/regen", params).then(function (result) {
          if (result && result.success) {
            showToast("🔄 已回退，正在重新发送...", "success");
            // QwenPaw 2.3+ 前端已无 qwenpaw-sender-input / qwenpaw-sender-actions-btn
            // 类名，DOM 回填 + 模拟点击方案整体失效。改走官方 HTTP API 直接发送：
            // 既绕开不稳定的聊天窗按钮定位，又能把完整 content（含附件）原样回灌。
            var content = result.rewound_content;
            if (!Array.isArray(content) || content.length === 0) {
              content = [{ type: "text", text: result.rewound_message || "" }];
            }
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
              // 否则 401/409/400 会静默失败（此时用户消息已被 regen 删除）。
              if (!resp.ok) {
                showToast("重新生成失败：发送返回 " + resp.status +
                  "（消息已回退，请手动重发或刷新）", "error");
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
   * 创建检查按钮 — 用 created_at 匹配会话文件中的消息并展示完整 JSON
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

        var createdAt = ctx.data.created_at;
        if (createdAt === undefined || createdAt === null) {
          showToast("ctx.data.created_at 不存在", "error");
          return;
        }
        // v2.5.4：流式中刷新页面，气泡可能既无 original_id 且 created_at=0
        // （消息尚未持久化）——任何定位方式都无效，直接提示等待，不发后端请求
        if (Number(createdAt) === 0) {
          showToast("找不到消息：agent 正在流式输出，请等回复完成后刷新网页再试", "error");
          return;
        }

        var sessionId = getSessionId();
        if (!sessionId) {
          showToast("无法获取会话 ID", "error");
          return;
        }
        var userInfo = getUserSessionInfo();
        var originalId = getOriginalId(ctx);

        // 调后端 API
        var role = getBubbleRole(ctx);
        var params = {
          session_id: sessionId,
          user_id: userInfo.user_id,
          channel: userInfo.channel,
          created_at: String(createdAt),
          role: role,
        };
        // v2.5.3：assistant 刷新前（无 original_id）走区间匹配，completed_at 必填
        if (role === "assistant" && !originalId) {
          var completedAt = ctx.data.completed_at;
          if (completedAt === undefined || completedAt === null ||
              String(completedAt).trim() === "") {
            showToast("completed_at 缺失：官方可能修改了消息结构，请联系开发者检查", "error");
            return;
          }
          params.completed_at = String(completedAt);
        }
        if (originalId) {
          params.original_id = originalId;
        }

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
      chat.requestActions.add(PLUGIN_NAME, makeForkButton());
      if (DEBUG) {
        chat.requestActions.add(PLUGIN_NAME, makeDebugButton());
        chat.requestActions.add(PLUGIN_NAME, makeInspectButton());
      }
      // 助手消息气泡按钮：🗑 🔄 ⏪ 🍴
      chat.actions.add(PLUGIN_NAME, makeDeleteButton());
      chat.actions.add(PLUGIN_NAME, makeRegenButton());
      chat.actions.add(PLUGIN_NAME, makeRewindButton());
      chat.actions.add(PLUGIN_NAME, makeForkButton());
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
  // 以下是被 original_id / created_at 方案替代的旧版文本匹配代码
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

})();