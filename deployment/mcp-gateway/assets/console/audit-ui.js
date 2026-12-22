(() => {
  "use strict";
  const labels = {success:"成功", denied:"拒绝", error:"失败", unknown:"待确认",
    save:"保存",revoke_access:"取消授权",publish:"发布", update:"修改", withdraw:"撤回", authorize:"授权", create:"创建", delete:"删除"};
  const discoveryActions = ["initialize", "notifications/initialized", "tools/list"];
  let current;
  function eventType(event) {
    if (event.kind === "config") return "配置变更";
    const action = String(event.action || "");
    if (action === "tools/call" || action.startsWith("tools/call / ")) return "工具调用";
    if (discoveryActions.some((name) => action === name || action.startsWith(name + " / "))) return "工具发现";
    return "工具访问";
  }
  function start() {
    const form = document.querySelector(".mcp-audit-page form");
    const status = document.querySelector(".mcp-audit-page #status");
    const rows = document.querySelector(".mcp-audit-page tbody");
    if (!form || !status || !rows || form.dataset.ready === "1") return;
    form.dataset.ready = "1";
    form.elements.service.value = new URLSearchParams(location.search).get("service") || "";
    async function refresh() {
      if (current) current.abort();
      current = new AbortController();
      const params = new URLSearchParams();
      for (const [name, value] of new FormData(form)) {
        if (value) params.set(name, ["from","to"].includes(name) ? new Date(value).toISOString() : value.trim());
      }
      status.textContent = "正在读取审计记录…";
      rows.replaceChildren();
      try {
        const headers = {};
        const token = localStorage.getItem("token");
        if (token) headers.Authorization = token;
        const response = await fetch("/mcp-admin/events?" + params, {headers, credentials:"same-origin",cache:"no-store",signal:current.signal});
        if ([401,403].includes(response.status)) {
          status.textContent = "请使用有管理权限的账号登录，再打开审计记录。";return;
        }
        if (!response.ok) throw Error();
        const result = await response.json();
        if (!Array.isArray(result.events)) throw Error();
        for (const event of result.events) {
          const row = rows.insertRow();
          const when = new Date(event.time);
          const values = [Number.isNaN(+when) ? event.time : when.toLocaleString("zh-CN"),
            eventType(event),event.actor==="unknown"?"未识别":event.actor,event.service,event.tool,event.action==="unknown"?"—":labels[event.action]||event.action,Array.isArray(event.summary)?event.summary.join("、"):event.summary,
            labels[event.outcome]||event.outcome,event.status,event.request_id];
          for (const value of values) row.insertCell().textContent = value == null || value === "" || value === "unknown" ? "—" : String(value);
        }
        status.textContent = result.events.length ? "显示最近 "+result.events.length+" 条记录" : "没有匹配的审计记录";
      } catch (error) {
        if (error.name!=="AbortError") status.textContent="审计数据暂时无法读取，请重试。";
      }
    }
    form.addEventListener("submit",event=>{event.preventDefault();refresh();});
    refresh();
  }
  window.mcpMountAudit = start;
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start, {once:true});
  else start();
})();
