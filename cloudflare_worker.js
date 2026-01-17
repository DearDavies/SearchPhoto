const STORE_KEY = "lan_target";

function escapeHtml(value) {
  return String(value || "").replace(/[&<>"']/g, (m) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  }[m]));
}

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

function jsonResponse(obj, status = 200) {
  return new Response(JSON.stringify(obj), {
    status,
    headers: { "Content-Type": "application/json; charset=utf-8" },
  });
}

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
    const url = new URL(request.url);
    if (request.method === "POST" && url.pathname === "/update") {
      const token = request.headers.get("X-Auth-Token") || "";
      if (env.UPDATE_TOKEN && token !== env.UPDATE_TOKEN) {
        return jsonResponse({ ok: false, msg: "未授权" }, 401);
      }
      let body = null;
      try {
        body = await request.json();
      } catch {
        return jsonResponse({ ok: false, msg: "JSON 格式无效" }, 400);
      }
      const targetUrl = String(body?.url || "");
      if (!targetUrl || !isPrivateUrl(targetUrl)) {
        return jsonResponse({ ok: false, msg: "局域网地址无效" }, 400);
      }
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

    return new Response("未找到资源", { status: 404 });
  },
};
