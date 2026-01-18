// 存储在 KV 中的固定键名
const STORE_KEY = "lan_target";

// 函数名：escapeHtml
// 功能作用：对字符串做 HTML 转义，避免注入。
// 参数意义：
//   - value: 任意输入值。
// 返回值：转义后的字符串。
function escapeHtml(value) {
  return String(value || "").replace(/[&<>"']/g, (m) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  }[m]));
}

// 函数名：renderPage
// 功能作用：根据 KV 中的数据渲染 HTML 页面。
// 参数意义：
//   - data: KV 读取到的对象（包含 url/ip/port/hostname/updatedAt）。
// 返回值：HTML 字符串。
function renderPage(data) {
  const url = escapeHtml(data.url || "");
  const ip = escapeHtml(data.ip || "");
  const port = escapeHtml(data.port || "");
  const host = escapeHtml(data.hostname || "");
  const updated = escapeHtml(data.updatedAt || "");
  return `<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>局域网跳转</title>
  <style>
    body { font-family: ui-sans-serif, system-ui, sans-serif; margin: 24px; }
    .card { border: 1px solid #ddd; border-radius: 10px; padding: 16px; max-width: 720px; }
    .muted { color: #666; font-size: 13px; }
    a { word-break: break-all; }
  </style>
</head>
<body>
  <div class="card">
    <h2>局域网地址</h2>
    <div class="muted">更新时间：${updated || "无"}</div>
    <p><strong>目标地址：</strong> <a id="target" href="${url}">${url}</a></p>
    <p class="muted">IP：${ip || "无"}  端口：${port || "无"}  主机名：${host || "无"}</p>
    <p class="muted">1 秒后自动跳转...</p>
  </div>
  <script>
    const target = document.getElementById("target");
    if (target && target.href) {
      setTimeout(() => { window.location.href = target.href; }, 1000);
    }
  </script>
</body>
</html>`;
}

// 函数名：jsonResponse
// 功能作用：统一生成 JSON 响应。
// 参数意义：
//   - obj: 响应对象。
//   - status: HTTP 状态码（默认 200）。
// 返回值：Response 对象。
function jsonResponse(obj, status = 200) {
  return new Response(JSON.stringify(obj), {
    status,
    headers: { "Content-Type": "application/json; charset=utf-8" },
  });
}

// 函数名：isPrivateUrl
// 功能作用：判断是否为局域网地址（10.* / 172.16-31.* / 192.168.*）。
// 参数意义：
//   - urlString: 待校验的 URL 字符串。
// 返回值：true 表示是局域网地址。
function isPrivateUrl(urlString) {
  try {
    const url = new URL(urlString);
    if (url.protocol !== "http:" && url.protocol !== "https:") return false;
    const host = url.hostname;
    return (
      host.startsWith("192.168.") ||
      host.startsWith("10.") ||
      /^172\.(1[6-9]|2\d|3[0-1])\./.test(host)
    );
  } catch {
    return false;
  }
}

export default {
  async fetch(request, env) {
    // 统一解析请求 URL
    const url = new URL(request.url);
    if (request.method === "POST" && url.pathname === "/update") {
      // 1) 鉴权：校验 X-Auth-Token
      const token = request.headers.get("X-Auth-Token") || "";
      if (env.UPDATE_TOKEN && token !== env.UPDATE_TOKEN) {
        return jsonResponse({ ok: false, msg: "未授权" }, 401);
      }
      let body = null;
      try {
        // 2) 解析 JSON 负载
        body = await request.json();
      } catch {
        return jsonResponse({ ok: false, msg: "JSON 格式无效" }, 400);
      }
      // 3) 校验 URL 必须为局域网地址
      const targetUrl = String(body?.url || "");
      if (!targetUrl || !isPrivateUrl(targetUrl)) {
        return jsonResponse({ ok: false, msg: "局域网地址无效" }, 400);
      }
      // 4) 组装并写入 KV
      const data = {
        url: targetUrl,
        ip: String(body?.ip || ""),
        port: String(body?.port || ""),
        hostname: String(body?.hostname || ""),
        updatedAt: new Date().toISOString(),
      };
      await env.LAN_KV.put(STORE_KEY, JSON.stringify(data));
      return jsonResponse({ ok: true });
    }

    if (request.method === "GET" && url.pathname === "/") {
      // 读取 KV 并渲染 HTML
      const data = await env.LAN_KV.get(STORE_KEY, "json");
      if (!data || !data.url) {
        return new Response("未找到局域网目标地址，请先在电脑上运行上报脚本。", {
          status: 404,
          headers: { "Content-Type": "text/plain; charset=utf-8" },
        });
      }
      return new Response(renderPage(data), {
        headers: { "Content-Type": "text/html; charset=utf-8" },
      });
    }

    // 未匹配的路径直接 404
    return new Response("未找到资源", { status: 404 });
  },
};
