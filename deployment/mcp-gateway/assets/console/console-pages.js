(() => {
  "use strict";
  const pages = {
    "/topology": {title: "配置拓扑", kind: "topology"},
    "/audit": {title: "审计记录", kind: "audit"},
    "/roles": {title: "角色管理", kind: "roles"},
    "/users": {title: "用户管理", kind: "users"},
  };
  const rolesMarkup = '<div id="mcp-roles" class="mcp-gov-page"><div class="mcp-gov-toolbar"><p data-status role="status"></p><button type="button" data-create>创建角色</button></div><div class="table-scroll"><table><thead><tr><th>角色名称</th><th>用户数</th><th>用户</th><th>操作</th></tr></thead><tbody data-list></tbody></table></div><p data-empty hidden>还没有角色。点击「创建角色」后，再从用户列表中搜索添加成员。</p><div class="mcp-gov-drawer" data-drawer hidden><div class="mcp-gov-drawer-card"><h3 data-drawer-title></h3><form data-drawer-form></form></div></div></div>';
  const usersMarkup = '<div id="mcp-users" class="mcp-gov-page"><div class="mcp-gov-toolbar"><p data-status role="status"></p><div class="mcp-gov-toolbar-actions"><input type="search" data-search placeholder="搜索邮箱或用户 ID"><button type="button" data-import>Excel 导入</button><input type="file" data-import-file accept=".xlsx,.csv" hidden><button type="button" data-create>创建用户</button></div></div><div class="table-scroll"><table><thead><tr><th>邮箱</th><th>用户 ID</th><th>操作</th></tr></thead><tbody data-list></tbody></table></div><p data-empty hidden>还没有用户。可以创建用户，或按 Excel 导入邮箱和用户 ID。</p><div class="mcp-gov-drawer" data-drawer hidden><div class="mcp-gov-drawer-card"><h3 data-drawer-title></h3><form data-drawer-form></form></div></div></div>';
  const auditMarkup = '<div class="mcp-audit-page"><form><div class="mcp-audit-filters"><label>类型<select name="type"><option value="">全部</option><option value="call">工具调用</option><option value="discovery">工具发现</option><option value="config">配置变更</option></select></label><label>服务<input name="service"></label><label>工具<input name="tool"></label><label>主体<input name="actor"></label><label>结果<select name="outcome"><option value="">全部</option><option value="success">成功</option><option value="denied">拒绝</option><option value="error">失败</option><option value="unknown">待确认</option></select></label><label>请求 ID<input name="request_id"></label></div><div class="mcp-audit-range"><label>开始时间<input type="datetime-local" name="from"></label><label>结束时间<input type="datetime-local" name="to"></label><button type="submit">查询</button></div></form><p id="status" role="status"></p><div class="table-scroll"><table><thead><tr><th>时间</th><th>类型</th><th>主体</th><th>服务</th><th>工具</th><th>操作</th><th>涉及配置</th><th>结果</th><th>HTTP</th><th>请求 ID</th></tr></thead><tbody></tbody></table></div></div>';

  function currentPage() {
    return pages[location.pathname] || null;
  }

  function ensureStyles() {
    if (!document.querySelector('link[data-mcp-topology-css]')) {
      const link = document.createElement("link");
      link.rel = "stylesheet";
      link.href = "/css/mcp-topology.css?v=flow9";
      link.dataset.mcpTopologyCss = "1";
      document.head.appendChild(link);
    }
    if (!document.querySelector('link[data-mcp-audit-css]')) {
      const link = document.createElement("link");
      link.rel = "stylesheet";
      link.href = "/css/mcp-admin.css?v=limit-input";
      link.dataset.mcpAuditCss = "1";
      document.head.appendChild(link);
    }
  }

  function pageRoot(kind) {
    if (kind === "topology") return document.getElementById("topology");
    if (kind === "roles") return document.getElementById("mcp-roles");
    if (kind === "users") return document.getElementById("mcp-users");
    return document.querySelector(".mcp-audit-page");
  }

  function overlay() {
    return document.querySelector("[data-mcp-page-root]");
  }

  function showNative() {
    document.querySelectorAll("[data-mcp-native-hidden]").forEach((el) => {
      el.hidden = false;
      delete el.dataset.mcpNativeHidden;
    });
    const host = overlay();
    if (host) host.remove();
  }

  function hideNative(content) {
    [...content.children].forEach((child) => {
      if (child.dataset.mcpPageRoot) return;
      child.hidden = true;
      child.dataset.mcpNativeHidden = "1";
    });
  }

  function render(page) {
    const content = document.querySelector(".ant-pro-layout-content");
    if (!content) return false;
    ensureStyles();
    document.title = page.title + " · 企小勤 MCP 安全网关";
    hideNative(content);
    let host = overlay();
    if (!host || host.dataset.mcpPageRoot !== page.kind) {
      if (host) host.remove();
      host = document.createElement("div");
      host.dataset.mcpPageRoot = page.kind;
      host.innerHTML = '<div class="ant-pro-page-container"><div class="ant-page-header ant-pro-page-container-warp-page-header ant-page-header-ghost"><div class="ant-page-header-heading"><div class="ant-page-header-heading-left"><span class="ant-page-header-heading-title" title="' + page.title + '">' + page.title + '</span></div></div></div><div class="ant-pro-grid-content"><div class="ant-pro-grid-content-children">' + (page.kind === "topology" ? '<div id="topology"></div>' : page.kind === "roles" ? rolesMarkup : page.kind === "users" ? usersMarkup : auditMarkup) + "</div></div></div>";
      content.appendChild(host);
    }
    if (page.kind === "topology" && window.mcpMountTopology) window.mcpMountTopology();
    if (page.kind === "audit" && window.mcpMountAudit) window.mcpMountAudit();
    if (page.kind === "roles" && window.mcpMountRoles) window.mcpMountRoles();
    if (page.kind === "users" && window.mcpMountUsers) window.mcpMountUsers();
    return Boolean(pageRoot(page.kind));
  }

  function sync() {
    const page = currentPage();
    document.documentElement.dataset.mcpPage = page ? page.kind : "";
    if (!page) {
      showNative();
      return;
    }
    render(page);
  }

  function needsRender(page) {
    const content = document.querySelector(".ant-pro-layout-content");
    const host = overlay();
    const nativeVisible = content && [...content.children].some((child) => !child.dataset.mcpPageRoot && !child.hidden);
    return !content || !host || host.dataset.mcpPageRoot !== page.kind || !pageRoot(page.kind) || nativeVisible;
  }

  const observer = new MutationObserver(() => {
    const page = currentPage();
    if (!page) {
      if (overlay()) showNative();
      return;
    }
    if (needsRender(page)) render(page);
  });
  observer.observe(document.documentElement, {childList: true, subtree: true});
  window.addEventListener("popstate", sync);
  const wrap = (method) => {
    const original = history[method];
    history[method] = function () {
      const result = original.apply(this, arguments);
      sync();
      return result;
    };
  };
  wrap("pushState");
  wrap("replaceState");
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", sync, {once: true});
  else sync();
})();
