(() => {
  "use strict";

  function headers() {
    const result = { Accept: "application/json" };
    try {
      const token = localStorage.getItem("token");
      if (token) result.Authorization = token;
    } catch (_error) {}
    return result;
  }

  async function request(path, options) {
    const response = await fetch(path, Object.assign({
      credentials: "same-origin",
      cache: "no-store",
      headers: headers(),
    }, options || {}));
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) {
      const error = new Error(payload.error || "request_failed");
      error.status = response.status;
      throw error;
    }
    return payload;
  }

  function send(path, method, body) {
    return request(path, {
      method,
      headers: Object.assign(headers(), { "Content-Type": "application/json" }),
      body: JSON.stringify(body || {}),
    });
  }

  function el(tag, attrs, children) {
    const node = document.createElement(tag);
    Object.entries(attrs || {}).forEach(([key, value]) => {
      if (key === "className") node.className = value;
      else if (key === "text") node.textContent = value;
      else node.setAttribute(key, value);
    });
    (children || []).forEach((child) => node.appendChild(child));
    return node;
  }

  function userLabel(user, fallbackId) {
    if (user && user.name && user.user_id) return user.name + "（" + user.user_id + "）";
    return fallbackId || "";
  }

  function fileToBase64(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => {
        const result = String(reader.result || "");
        const comma = result.indexOf(",");
        resolve(comma >= 0 ? result.slice(comma + 1) : result);
      };
      reader.onerror = () => reject(reader.error || new Error("read_failed"));
      reader.readAsDataURL(file);
    });
  }

  window.mcpMountUsers = async function mcpMountUsers() {
    const root = document.getElementById("mcp-users");
    if (!root || root.dataset.ready === "1") return;
    root.dataset.ready = "1";
    const status = root.querySelector("[data-status]");
    const list = root.querySelector("[data-list]");
    const empty = root.querySelector("[data-empty]");
    const drawer = root.querySelector("[data-drawer]");
    const drawerTitle = root.querySelector("[data-drawer-title]");
    const drawerForm = root.querySelector("[data-drawer-form]");
    const search = root.querySelector("[data-search]");
    const importButton = root.querySelector("[data-import]");
    const importFile = root.querySelector("[data-import-file]");
    let users = [];

    function closeDrawer() {
      drawer.hidden = true;
      drawerForm.replaceChildren();
    }

    async function saveUsers(next, message) {
      const payload = await send("/mcp-admin/governance/users", "PUT", { users: next });
      users = payload.users || [];
      renderList();
      status.textContent = message;
    }

    function visibleUsers() {
      const keyword = (search.value || "").trim().toLowerCase();
      if (!keyword) return users;
      return users.filter((user) => (user.name + " " + user.user_id).toLowerCase().includes(keyword));
    }

    function renderList() {
      const rows = visibleUsers();
      list.replaceChildren();
      empty.hidden = users.length > 0;
      rows.forEach((user) => {
        const row = el("tr");
        row.appendChild(el("td", { text: user.name }));
        row.appendChild(el("td", { text: user.user_id }));
        const actions = el("td", { className: "mcp-gov-actions" });
        const edit = el("button", { type: "button", className: "mcp-gov-link", text: "编辑" });
        const remove = el("button", { type: "button", className: "mcp-gov-link mcp-gov-danger", text: "删除" });
        edit.addEventListener("click", () => openEditor(user));
        remove.addEventListener("click", async () => {
          if (!window.confirm("删除用户 " + user.name + "（" + user.user_id + "）？该用户也会从角色中移除。")) return;
          try {
            await saveUsers(users.filter((item) => item.user_id !== user.user_id), "已删除用户 " + user.user_id);
          } catch (_error) {
            status.textContent = "删除失败。";
          }
        });
        actions.appendChild(edit);
        actions.appendChild(remove);
        row.appendChild(actions);
        list.appendChild(row);
      });
    }

    function openEditor(user) {
      drawer.hidden = false;
      drawerTitle.textContent = user ? "编辑用户" : "创建用户";
      drawerForm.replaceChildren();
      const name = el("input", { name: "name", required: "required", maxlength: "64" });
      const userId = el("input", { name: "user_id", required: "required", maxlength: "128" });
      if (user) {
        name.value = user.name;
        userId.value = user.user_id;
        userId.readOnly = true;
      }
      drawerForm.appendChild(el("label", { text: "邮箱" }, [name]));
      drawerForm.appendChild(el("label", { text: "用户 ID" }, [userId]));
      const actions = el("div", { className: "mcp-gov-drawer-actions" });
      const cancel = el("button", { type: "button", className: "mcp-gov-secondary", text: "取消" });
      const submit = el("button", { type: "submit", text: "保存" });
      cancel.addEventListener("click", closeDrawer);
      actions.appendChild(cancel);
      actions.appendChild(submit);
      drawerForm.appendChild(actions);
      drawerForm.onsubmit = async (event) => {
        event.preventDefault();
        const nextName = name.value.trim();
        const nextId = userId.value.trim();
        if (!nextName || !nextId) return;
        if (!user && users.some((item) => item.user_id === nextId)) {
          status.textContent = "用户 ID 已存在。";
          return;
        }
        try {
          const next = user
            ? users.map((item) => item.user_id === user.user_id ? { name: nextName, user_id: item.user_id } : item)
            : users.concat([{ name: nextName, user_id: nextId }]);
          await saveUsers(next, user ? "已保存用户 " + nextId : "已创建用户 " + nextId);
          closeDrawer();
        } catch (_error) {
          status.textContent = "保存用户失败。用户 ID 只能包含字母、数字和 ._:@-。";
        }
      };
      name.focus();
    }

    root.querySelector("[data-create]").addEventListener("click", () => openEditor(null));
    search.addEventListener("input", renderList);
    importButton.addEventListener("click", () => importFile.click());
    importFile.addEventListener("change", async () => {
      const file = importFile.files && importFile.files[0];
      importFile.value = "";
      if (!file) return;
      status.textContent = "正在导入 " + file.name + "…";
      try {
        const payload = await send("/mcp-admin/governance/users/import", "POST", {
          filename: file.name,
          content_base64: await fileToBase64(file),
        });
        users = payload.users || [];
        renderList();
        const extra = (payload.errors || []).length ? "，有 " + payload.errors.length + " 行未导入" : "";
        status.textContent = "已导入 " + (payload.imported || 0) + " 个用户，更新 " + (payload.updated || 0) + " 个" + extra + "。";
      } catch (error) {
        status.textContent = error.message === "unsupported_import"
          ? "请上传 .xlsx 或 .csv 文件，表头为邮箱和用户 ID。"
          : "导入失败。请确认第一行是邮箱和用户 ID。";
      }
    });
    drawer.addEventListener("click", (event) => {
      if (event.target === drawer) closeDrawer();
    });

    status.textContent = "正在读取用户…";
    try {
      const payload = await request("/mcp-admin/governance/users");
      users = payload.users || [];
      renderList();
      status.textContent = "";
    } catch (_error) {
      status.textContent = "无法读取用户，请确认已登录管理台。";
    }
  };

  window.mcpMountRoles = async function mcpMountRoles() {
    const root = document.getElementById("mcp-roles");
    if (!root || root.dataset.ready === "1") return;
    root.dataset.ready = "1";
    const status = root.querySelector("[data-status]");
    const list = root.querySelector("[data-list]");
    const empty = root.querySelector("[data-empty]");
    const drawer = root.querySelector("[data-drawer]");
    const drawerCard = root.querySelector(".mcp-gov-drawer-card");
    const drawerTitle = root.querySelector("[data-drawer-title]");
    const drawerForm = root.querySelector("[data-drawer-form]");
    let roles = [];
    let catalog = [];

    function closeDrawer() {
      drawer.hidden = true;
      drawerForm.replaceChildren();
      if (drawerCard) drawerCard.classList.remove("mcp-role-drawer");
    }

    function catalogUser(userId) {
      return catalog.find((item) => item.user_id === userId) || { name: userId, user_id: userId };
    }

    async function saveRoles(next, message) {
      const payload = await send("/mcp-admin/governance/roles", "PUT", { roles: next });
      roles = payload.roles || [];
      renderList();
      status.textContent = message;
    }

    function renderList() {
      list.replaceChildren();
      empty.hidden = roles.length > 0;
      roles.forEach((role) => {
        const row = el("tr");
        row.appendChild(el("td", { text: role.name }));
        row.appendChild(el("td", { text: String((role.users || []).length) }));
        row.appendChild(el("td", { text: (role.users || []).map((userId) => userLabel(catalogUser(userId), userId)).join("、") || "—" }));
        const actions = el("td", { className: "mcp-gov-actions" });
        const configure = el("button", { type: "button", className: "mcp-gov-link", text: "配置" });
        const remove = el("button", { type: "button", className: "mcp-gov-link mcp-gov-danger", text: "删除" });
        configure.addEventListener("click", () => openConfigure(role));
        remove.addEventListener("click", async () => {
          if (!window.confirm("删除角色 " + role.name + "？")) return;
          try {
            await saveRoles(roles.filter((item) => item.name !== role.name), "已删除角色 " + role.name);
          } catch (error) {
            status.textContent = error.status === 409 ? "该角色仍被工具引用，请先在工具权限中解除引用。" : "删除失败。";
          }
        });
        actions.appendChild(configure);
        actions.appendChild(remove);
        row.appendChild(actions);
        list.appendChild(row);
      });
    }

    function openCreate() {
      drawer.hidden = false;
      if (drawerCard) drawerCard.classList.remove("mcp-role-drawer");
      drawerTitle.textContent = "创建角色";
      drawerForm.replaceChildren();
      const name = el("input", { name: "name", required: "required", maxlength: "64" });
      drawerForm.appendChild(el("label", { text: "角色名称" }, [name]));
      const actions = el("div", { className: "mcp-gov-drawer-actions" });
      const cancel = el("button", { type: "button", className: "mcp-gov-secondary", text: "取消" });
      const submit = el("button", { type: "submit", text: "确定" });
      cancel.addEventListener("click", closeDrawer);
      actions.appendChild(cancel);
      actions.appendChild(submit);
      drawerForm.appendChild(actions);
      drawerForm.onsubmit = async (event) => {
        event.preventDefault();
        const roleName = name.value.trim();
        if (!roleName) return;
        if (roles.some((item) => item.name === roleName)) {
          status.textContent = "角色名称已存在。";
          return;
        }
        try {
          await saveRoles(roles.concat([{ name: roleName, users: [] }]), "已创建角色 " + roleName);
          closeDrawer();
          const created = roles.find((item) => item.name === roleName);
          if (created) openConfigure(created);
        } catch (_error) {
          status.textContent = "创建角色失败。角色名称不能为空，最长 64 个字符。";
        }
      };
      name.focus();
    }

    function openConfigure(role) {
      drawer.hidden = false;
      if (drawerCard) drawerCard.classList.add("mcp-role-drawer");
      drawerTitle.textContent = "配置角色 " + role.name;
      drawerForm.replaceChildren();
      const selected = [...(role.users || [])];
      const picker = el("div", { className: "mcp-user-picker" });
      const search = el("input", { type: "search", placeholder: "搜索邮箱或用户 ID" });
      const results = el("div", { className: "mcp-user-picker-results" });
      const selectedBox = el("div", { className: "mcp-user-picker-selected" });
      picker.appendChild(el("p", { text: catalog.length ? "从用户列表中搜索并添加成员。" : "还没有用户。请先到用户管理中创建或导入用户。" }));
      picker.appendChild(search);
      picker.appendChild(results);
      picker.appendChild(el("p", { text: "已选用户" }));
      picker.appendChild(selectedBox);
      drawerForm.appendChild(picker);

      function renderPicker() {
        const keyword = search.value.trim().toLowerCase();
        results.replaceChildren();
        const matches = catalog.filter((user) => {
          if (selected.includes(user.user_id)) return false;
          if (!keyword) return true;
          return (user.name + " " + user.user_id).toLowerCase().includes(keyword);
        }).slice(0, 20);
        if (!matches.length) {
          results.appendChild(el("p", { text: catalog.length ? "没有匹配的用户。" : "用户列表为空。" }));
        }
        matches.forEach((user) => {
          const row = el("div", { className: "mcp-user-picker-row" });
          row.appendChild(el("span", { text: userLabel(user) }));
          const add = el("button", { type: "button", className: "mcp-gov-link", text: "添加" });
          add.addEventListener("click", () => {
            if (!selected.includes(user.user_id)) selected.push(user.user_id);
            renderPicker();
          });
          row.appendChild(add);
          results.appendChild(row);
        });
        selectedBox.replaceChildren();
        if (!selected.length) selectedBox.appendChild(el("p", { text: "尚未添加用户。" }));
        selected.forEach((userId) => {
          const row = el("div", { className: "mcp-user-picker-row" });
          row.appendChild(el("span", { text: userLabel(catalogUser(userId), userId) }));
          const remove = el("button", { type: "button", className: "mcp-gov-link mcp-gov-danger", text: "移除" });
          remove.addEventListener("click", () => {
            const index = selected.indexOf(userId);
            if (index >= 0) selected.splice(index, 1);
            renderPicker();
          });
          row.appendChild(remove);
          selectedBox.appendChild(row);
        });
      }

      search.addEventListener("input", renderPicker);
      const actions = el("div", { className: "mcp-gov-drawer-actions" });
      const cancel = el("button", { type: "button", className: "mcp-gov-secondary", text: "取消" });
      const submit = el("button", { type: "submit", text: "保存" });
      cancel.addEventListener("click", closeDrawer);
      actions.appendChild(cancel);
      actions.appendChild(submit);
      drawerForm.appendChild(actions);
      drawerForm.onsubmit = async (event) => {
        event.preventDefault();
        try {
          await saveRoles(roles.map((item) => item.name === role.name ? {
            name: item.name,
            users: selected.slice(),
          } : item), "已保存角色 " + role.name);
          closeDrawer();
        } catch (_error) {
          status.textContent = "保存失败。";
        }
      };
      renderPicker();
      search.focus();
    }

    root.querySelector("[data-create]").addEventListener("click", openCreate);
    drawer.addEventListener("click", (event) => {
      if (event.target === drawer) closeDrawer();
    });

    status.textContent = "正在读取角色…";
    try {
      const [rolePayload, userPayload] = await Promise.all([
        request("/mcp-admin/governance/roles"),
        request("/mcp-admin/governance/users"),
      ]);
      roles = rolePayload.roles || [];
      catalog = userPayload.users || [];
      renderList();
      status.textContent = "";
    } catch (_error) {
      status.textContent = "无法读取角色，请确认已登录管理台。";
    }
  };

  function ensureStyles() {
    if (document.querySelector("link[data-mcp-gov-css]")) return;
    const link = document.createElement("link");
    link.rel = "stylesheet";
    link.href = "/css/mcp-admin.css?v=limit-input";
    link.dataset.mcpGovCss = "1";
    document.head.appendChild(link);
  }

  function currentServerName() {
    if (location.pathname !== "/mcp/detail") return "";
    return new URLSearchParams(location.search).get("name") || "";
  }

  async function readMcpServer(name) {
    const payload = await request("/v1/mcpServer/" + encodeURIComponent(name));
    const detail = payload && payload.data && typeof payload.data === "object" ? payload.data : payload;
    if (!detail || typeof detail !== "object") throw new Error("invalid_server");
    return detail;
  }

  function findTabBar() {
    const lists = [...document.querySelectorAll(".ant-tabs-nav-list")];
    return lists.find((list) => [...list.querySelectorAll(".ant-tabs-tab")].some((tab) => ["工具", "工具权限"].includes(tab.textContent.trim())))
      || lists[0]
      || document.querySelector("[role='tablist']");
  }

  function createDrawer() {
    return [...document.querySelectorAll(".ant-drawer-open")].find((drawer) =>
      ((drawer.querySelector(".ant-drawer-title") || {}).textContent || "").trim() === "创建MCP服务"
    );
  }

  function drawerFieldValue(drawer, label) {
    const item = [...drawer.querySelectorAll(".ant-form-item")].find((node) =>
      ((node.querySelector(".ant-form-item-label label") || {}).textContent || "").trim() === label
    );
    if (!item) return "";
    const input = item.querySelector("input, textarea");
    if (input && input.value) return input.value.trim();
    const selected = item.querySelector(".ant-select-selection-item");
    return selected ? selected.textContent.trim() : "";
  }

  function createServerType(drawer) {
    const label = drawerFieldValue(drawer, "服务类型");
    if (label === "直接路由" || label === "DIRECT_ROUTE") return "DIRECT_ROUTE";
    if (label === "OpenAPI" || label === "OPEN_API") return "OPEN_API";
    if (label === "DB" || label === "DATABASE") return "DATABASE";
    return "";
  }

  function attachCreateDiscovery() {
    if (!location.pathname.startsWith("/mcp")) return;
    const drawer = createDrawer();
    if (!drawer) return;
    ensureStyles();
    const body = drawer.querySelector(".ant-drawer-body") || drawer;
    let block = body.querySelector("[data-mcp-create-discovery]");
    if (!block) {
      block = el("div", { className: "mcp-create-discovery", "data-mcp-create-discovery": "1" });
      block.appendChild(el("p", { text: "发现凭据用于网关读取工具目录。入口发现凭据给产品同步目录，后端发现凭据只用于直连 MCP。创建后仍可在工具页更新。" }));
      const fields = el("div", { className: "mcp-discovery-fields" });
      const entryField = el("div", { className: "mcp-discovery-field" });
      entryField.appendChild(el("label", { text: "入口发现凭据" }, [
        el("input", { type: "password", name: "entry", autocomplete: "new-password" }),
      ]));
      const backendField = el("div", { className: "mcp-discovery-field", "data-backend-field": "1" });
      backendField.appendChild(el("label", { text: "后端发现凭据" }, [
        el("input", { type: "password", name: "backend", autocomplete: "new-password" }),
      ]));
      fields.appendChild(entryField);
      fields.appendChild(backendField);
      block.appendChild(fields);
      body.appendChild(block);
    }
    const backendField = block.querySelector("[data-backend-field]");
    const serverType = createServerType(drawer);
    if (backendField) backendField.hidden = serverType === "OPEN_API" || serverType === "DATABASE";
  }

  async function waitForCreatedServer(name) {
    for (let attempt = 0; attempt < 20; attempt += 1) {
      try {
        const detail = await readMcpServer(name);
        if (detail && (detail.name === name || !detail.name)) return detail;
      } catch (_error) {}
      await new Promise((resolve) => setTimeout(resolve, 250));
    }
    throw new Error("create_timeout");
  }

  async function saveCreateCredentials(pending) {
    if (!pending || !pending.name) return;
    let detail;
    try {
      detail = await waitForCreatedServer(pending.name);
    } catch (_error) {
      return;
    }
    const credentials = {};
    if (pending.entry) credentials.entry = pending.entry;
    if (detail.type === "DIRECT_ROUTE" && pending.backend) credentials.backend = pending.backend;
    if (Object.keys(credentials).length) {
      await send("/mcp-admin/governance/servers/" + encodeURIComponent(pending.name) + "/credentials", "PUT", credentials);
    } else {
      await request("/mcp-admin/governance/servers/" + encodeURIComponent(pending.name));
    }
    if (detail.type === "DIRECT_ROUTE" && pending.backend) {
      await send("/mcp-admin/governance/servers/" + encodeURIComponent(pending.name) + "/discover", "POST", {});
    }
  }

  function hideMcpConsumerAuth() {
    if (!location.pathname.startsWith("/mcp")) return;
    document.querySelectorAll(".ant-form-item").forEach((item) => {
      const label = ((item.querySelector(".ant-form-item-label label") || {}).textContent || "").trim();
      if (!["认证", "认证方式", "允许访问的消费者", "消费者认证", "请求认证"].includes(label)) return;
      item.hidden = true;
      item.style.display = "none";
      if (label !== "认证") return;
      const sw = item.querySelector(".ant-switch");
      if (sw && sw.classList.contains("ant-switch-checked") && sw.dataset.mcpAuthOff !== "1") {
        sw.dataset.mcpAuthOff = "1";
        sw.click();
      }
    });
    document.querySelectorAll("a, button").forEach((node) => {
      if ((node.textContent || "").trim() !== "创建消费者") return;
      const item = node.closest(".ant-form-item") || node;
      item.hidden = true;
      item.style.display = "none";
    });
  }

  function hideAuthTab() {
    if (location.pathname !== "/mcp/detail") return;
    const tabBar = findTabBar();
    if (!tabBar) return;
    const tabs = [...tabBar.querySelectorAll(".ant-tabs-tab")];
    let hidActive = false;
    tabs.forEach((tab) => {
      const label = tab.textContent.trim();
      if (label !== "请求认证" && label !== "消费者认证") return;
      tab.hidden = true;
      tab.style.display = "none";
      if (tab.classList.contains("ant-tabs-tab-active")) hidActive = true;
    });
    const queryTab = new URLSearchParams(location.search).get("tab");
    if (hidActive || queryTab === "auth") {
      const fallback = tabs.find((tab) => ["工具", "工具权限"].includes(tab.textContent.trim()))
        || tabs.find((tab) => tab.textContent.trim() === "基本信息");
      if (fallback && !fallback.classList.contains("ant-tabs-tab-active")) fallback.click();
    }
  }

  function roleSelect(tool, roles, selected) {
    const wrap = el("div", { className: "mcp-role-select", "data-tool": tool });
    const trigger = el("button", { type: "button", className: "mcp-role-select-trigger" });
    const menu = el("div", { className: "mcp-role-select-menu", hidden: "hidden" });
    const search = el("input", { type: "search", placeholder: "搜索角色", className: "mcp-role-select-search" });
    const list = el("div", { className: "mcp-role-select-list" });
    const chosen = new Set(selected);

    function renderTrigger() {
      const values = [...chosen];
      wrap.dataset.selected = JSON.stringify(values);
      trigger.replaceChildren();
      if (!values.length) {
        trigger.appendChild(el("span", { className: "mcp-role-select-placeholder", text: "请选择角色" }));
      } else {
        values.forEach((role) => trigger.appendChild(el("span", { className: "mcp-role-select-tag", text: role })));
      }
    }

    function renderList(filter) {
      const keyword = (filter || "").trim().toLowerCase();
      list.replaceChildren();
      roles.filter((role) => !keyword || role.toLowerCase().includes(keyword)).forEach((role) => {
        const label = el("label", { className: "mcp-role-select-option" });
        const box = el("input", { type: "checkbox", value: role });
        box.checked = chosen.has(role);
        box.addEventListener("change", () => {
          if (box.checked) chosen.add(role);
          else chosen.delete(role);
          renderTrigger();
        });
        label.appendChild(box);
        label.appendChild(document.createTextNode(role));
        list.appendChild(label);
      });
      if (!list.children.length) list.appendChild(el("p", { className: "mcp-gov-hint", text: "没有匹配的角色" }));
    }

    trigger.addEventListener("click", (event) => {
      event.stopPropagation();
      const open = menu.hidden;
      document.querySelectorAll(".mcp-role-select-menu").forEach((item) => { item.hidden = true; });
      menu.hidden = !open;
      if (!menu.hidden) search.focus();
    });
    search.addEventListener("input", () => renderList(search.value));
    menu.addEventListener("click", (event) => event.stopPropagation());
    wrap.appendChild(trigger);
    menu.appendChild(search);
    menu.appendChild(list);
    wrap.appendChild(menu);
    renderTrigger();
    renderList("");
    return wrap;
  }

  function moveInkBar(tabBar, tab) {
    const ink = tabBar.querySelector(".ant-tabs-ink-bar");
    if (!ink || !tab) return;
    ink.style.left = tab.offsetLeft + "px";
    ink.style.width = tab.offsetWidth + "px";
  }

  function toolsCard() {
    return [...document.querySelectorAll(".ant-card")].find((card) => (
      /工具\s*\(\d+\)/.test(card.textContent || "") || card.querySelector(".mcp-live-tools")
    ));
  }

  async function refreshTools(name) {
    if (typeof window.mcpRefreshLiveTools === "function") {
      await window.mcpRefreshLiveTools(name);
    }
    const card = toolsCard();
    const body = card && (card.querySelector(".ant-card-body") || card);
    const old = body && body.querySelector("[data-mcp-discovery]");
    if (old) old.remove();
    await attachDiscovery();
    const table = document.querySelector(".mcp-live-tools table");
    if (table) table.dataset.mcpRolesReady = "";
    await attachToolRoles();
  }

  async function attachDiscovery() {
    const name = currentServerName();
    const card = toolsCard();
    if (!name || !card) return;
    const body = card.querySelector(".ant-card-body") || card;
    if (body.querySelector("[data-mcp-discovery]")) return;
    const form = el("form", { className: "mcp-gov-form mcp-discovery-form", "data-mcp-discovery": "1" });
    form.appendChild(el("p", { text: "正在读取发现凭据…" }));
    body.insertBefore(form, body.firstChild);
    try {
      const detail = await readMcpServer(name);
      const directRoute = detail.type === "DIRECT_ROUTE";
      let server = null;
      try {
        server = await request("/mcp-admin/governance/servers/" + encodeURIComponent(name));
      } catch (error) {
        if (directRoute) throw error;
      }
      form.replaceChildren();
      if (directRoute) {
        form.appendChild(el("p", { text: "发现凭据只显示是否已配置，不会回显明文。留空表示保持原值。后端发现凭据只用于直连 MCP，网关用它向后端读取工具目录。保存后会重新发现工具。工具未选择角色时，不做用户授权。" }));
      } else {
        form.appendChild(el("p", { text: "该服务后端是 OpenAPI，工具来自接口定义，不配置后端发现凭据。入口发现凭据只显示是否已配置，不会回显明文。留空表示保持原值。工具未选择角色时，不做用户授权。" }));
      }
      const fields = el("div", { className: "mcp-discovery-fields" });
      if (server) {
        const entryField = el("div", { className: "mcp-discovery-field" });
        entryField.appendChild(el("p", { text: "入口发现凭据：" + (server.entry_credential_configured ? "已配置" : "未配置") }));
        entryField.appendChild(el("label", { text: "更新入口发现凭据" }, [el("input", { type: "password", name: "entry", autocomplete: "new-password" })]));
        fields.appendChild(entryField);
      }
      if (directRoute) {
        const backendField = el("div", { className: "mcp-discovery-field" });
        backendField.appendChild(el("p", { text: "后端发现凭据：" + (server.backend_credential_configured ? "已配置" : "未配置") }));
        backendField.appendChild(el("label", { text: "更新后端发现凭据" }, [el("input", { type: "password", name: "backend", autocomplete: "new-password" })]));
        fields.appendChild(backendField);
      }
      if (fields.childNodes.length) form.appendChild(fields);
      const actions = el("div", { className: "mcp-discovery-actions" });
      const save = el("button", { type: "submit", text: directRoute ? "保存并重新发现" : "保存" });
      actions.appendChild(save);
      if (directRoute) {
        actions.appendChild(el("button", { type: "button", text: "重新发现工具", "data-discover": "1" }));
      }
      const status = el("p", { "data-discovery-status": "1" });
      form.appendChild(actions);
      form.appendChild(status);
      const setDiscoveryStatus = (text) => {
        const current = document.querySelector("[data-discovery-status]");
        if (current) current.textContent = text;
      };
      const runDiscover = async () => {
        const result = await send("/mcp-admin/governance/servers/" + encodeURIComponent(name) + "/discover", "POST", {});
        await refreshTools(name);
        setDiscoveryStatus("已重新发现 " + ((result.tools || []).length) + " 个工具。");
      };
      form.addEventListener("submit", async (event) => {
        event.preventDefault();
        try {
          const credentials = {};
          if (directRoute && form.elements.backend && form.elements.backend.value) {
            credentials.backend = form.elements.backend.value;
          }
          if (form.elements.entry && form.elements.entry.value) credentials.entry = form.elements.entry.value;
          if (Object.keys(credentials).length) {
            await send("/mcp-admin/governance/servers/" + encodeURIComponent(name) + "/credentials", "PUT", credentials);
          }
          if (form.elements.backend) form.elements.backend.value = "";
          if (form.elements.entry) form.elements.entry.value = "";
          if (directRoute) {
            await runDiscover();
            setDiscoveryStatus("发现配置已保存，并已重新发现工具。");
          } else {
            setDiscoveryStatus("发现配置已保存。");
          }
        } catch (_error) {
          setDiscoveryStatus("保存发现配置失败。");
        }
      });
      const discover = form.querySelector("[data-discover]");
      if (discover) {
        discover.addEventListener("click", async () => {
          try {
            await runDiscover();
          } catch (_error) {
            setDiscoveryStatus("重新发现工具失败。");
          }
        });
      }
    } catch (_error) {
      form.replaceChildren(el("p", { text: "无法读取发现凭据配置。" }));
    }
  }

  async function attachToolRoles() {
    const name = currentServerName();
    const table = document.querySelector(".mcp-live-tools table");
    if (!name || !table || table.dataset.mcpRolesReady === "1") return;
    const header = table.querySelector("thead tr");
    if (header && ![...header.children].some((cell) => cell.textContent.trim() === "角色")) {
      header.appendChild(el("th", { "data-role-col": "1", text: "角色" }));
    }
    table.querySelectorAll("tbody tr").forEach((row) => {
      const tool = row.dataset.tool || (row.cells[0] && row.cells[0].textContent.trim());
      if (!tool) return;
      let cell = row.querySelector("[data-tool-roles]");
      if (!cell) {
        cell = el("td", { className: "mcp-tool-roles", "data-tool-roles": tool });
        row.appendChild(cell);
      }
      cell.textContent = "读取中…";
    });
    table.dataset.mcpRolesReady = "1";
    try {
      const server = await request("/mcp-admin/governance/servers/" + encodeURIComponent(name));
      table.querySelectorAll("tbody tr").forEach((row) => {
        const tool = row.dataset.tool || (row.cells[0] && row.cells[0].textContent.trim());
        const cell = row.querySelector("[data-tool-roles]");
        if (!tool || !cell) return;
        cell.replaceChildren();
        const selected = (server.tool_roles || {})[tool] || [];
        if (!(server.roles || []).length) {
          cell.appendChild(el("span", { text: "请先在角色管理中创建角色" }));
        } else {
          cell.appendChild(roleSelect(tool, server.roles, selected));
        }
      });
      const host = table.closest(".mcp-live-tools") || table.parentElement;
      if (host && !host.querySelector("[data-save-roles]")) {
        const save = el("button", { type: "button", "data-save-roles": "1", text: "保存工具角色" });
        const status = el("p", { "data-role-status": "1" });
        save.addEventListener("click", async () => {
          const tool_roles = {};
          table.querySelectorAll("tbody tr").forEach((row) => {
            const tool = row.dataset.tool || (row.cells[0] && row.cells[0].textContent.trim());
            if (tool) tool_roles[tool] = [];
          });
          table.querySelectorAll(".mcp-role-select").forEach((select) => {
            const tool = select.dataset.tool;
            if (!tool_roles[tool]) return;
            try {
              tool_roles[tool] = JSON.parse(select.dataset.selected || "[]");
            } catch (_error) {
              tool_roles[tool] = [];
            }
          });
          try {
            await send("/mcp-admin/governance/servers/" + encodeURIComponent(name), "PUT", { tool_roles });
            status.textContent = "工具角色已保存。";
          } catch (_error) {
            status.textContent = "保存工具角色失败。";
          }
        });
        host.appendChild(save);
        host.appendChild(status);
      }
    } catch (_error) {
      table.dataset.mcpRolesReady = "";
      table.querySelectorAll("[data-tool-roles]").forEach((cell) => {
        cell.textContent = "无法读取角色管理";
      });
    }
  }

  function limitValue(value) {
    return value ? String(value) : "";
  }

  function readLimitNumber(raw) {
    const text = String(raw || "").trim();
    if (!text) return null;
    const value = Number(text);
    if (!Number.isInteger(value) || value < 1) throw new Error("invalid_limit");
    return value;
  }

  function readUserQps(raw) {
    const text = String(raw || "").trim();
    if (!text) return {};
    const result = {};
    text.split(",").forEach((part) => {
      const item = part.trim();
      if (!item) return;
      const pieces = item.split("=");
      if (pieces.length !== 2) throw new Error("invalid_user_qps");
      const user = pieces[0].trim();
      const qps = readLimitNumber(pieces[1]);
      if (!user || !qps) throw new Error("invalid_user_qps");
      result[user] = qps;
    });
    return result;
  }

  function formatUserQps(userQps) {
    return Object.keys(userQps || {}).map((user) => user + "=" + userQps[user]).join(",");
  }

  async function renderLimits(panel, name) {
    panel.replaceChildren(el("p", { text: "正在读取限流策略…" }));
    const server = await request("/mcp-admin/governance/servers/" + encodeURIComponent(name));
    panel.replaceChildren();
    const defaults = el("form", { className: "mcp-gov-form mcp-limit-defaults", "data-mcp-limit-defaults": "1" });
    defaults.appendChild(el("p", { text: "服务默认限额。未单独配置的工具使用这里的每秒次数。发现频率只限制 tools/list，不占用员工工具额度。留空表示不额外限制。" }));
    defaults.appendChild(el("label", { text: "服务默认每秒次数" }, [el("input", { type: "number", name: "default_qps", min: "1", step: "1", value: limitValue(server.default_qps) })]));
    defaults.appendChild(el("label", { text: "发现每秒次数" }, [el("input", { type: "number", name: "discovery_qps", min: "1", step: "1", value: limitValue(server.discovery_qps) })]));
    panel.appendChild(defaults);
    const tools = server.tools || [];
    if (!tools.length) {
      panel.appendChild(el("p", { text: "当前服务还没有工具。直连 MCP 请先到工具权限页重新发现。" }));
      return;
    }
    const table = el("table", { className: "mcp-limit-table", "data-mcp-limit-table": "1" });
    const head = el("tr");
    ["工具名称", "每秒次数", "并发上限", "超时（秒）", "用户例外"].forEach((label) => head.appendChild(el("th", { text: label })));
    table.appendChild(el("thead", {}, [head]));
    const body = el("tbody");
    tools.forEach((tool) => {
      const limits = (server.tool_limits || {})[tool.name] || {};
      const row = el("tr", { "data-tool": tool.name });
      row.appendChild(el("td", { text: tool.name }));
      row.appendChild(el("td", { "data-limit-qps": tool.name }, [el("input", { type: "number", min: "1", step: "1", value: limitValue(limits.qps) })]));
      row.appendChild(el("td", { "data-limit-max_concurrent": tool.name }, [el("input", { type: "number", min: "1", step: "1", value: limitValue(limits.max_concurrent) })]));
      row.appendChild(el("td", { "data-limit-timeout_seconds": tool.name }, [el("input", { type: "number", min: "1", step: "1", value: limitValue(limits.timeout_seconds) })]));
      row.appendChild(el("td", { "data-limit-users": tool.name }, [el("input", { type: "text", placeholder: "user=次数,user=次数", value: formatUserQps(limits.user_qps) })]));
      body.appendChild(row);
    });
    table.appendChild(body);
    panel.appendChild(table);
    const save = el("button", { type: "button", "data-save-limits": "1", text: "保存限流配置" });
    const status = el("p", { "data-limit-status": "1" });
    save.addEventListener("click", async () => {
      try {
        const tool_limits = {};
        table.querySelectorAll("tbody tr").forEach((row) => {
          const tool = row.dataset.tool;
          if (!tool) return;
          tool_limits[tool] = {
            qps: readLimitNumber((row.querySelector("[data-limit-qps] input") || {}).value),
            max_concurrent: readLimitNumber((row.querySelector("[data-limit-max_concurrent] input") || {}).value),
            timeout_seconds: readLimitNumber((row.querySelector("[data-limit-timeout_seconds] input") || {}).value),
            user_qps: readUserQps((row.querySelector("[data-limit-users] input") || {}).value),
          };
        });
        await send("/mcp-admin/governance/servers/" + encodeURIComponent(name), "PUT", {
          default_qps: readLimitNumber(defaults.elements.default_qps.value),
          discovery_qps: readLimitNumber(defaults.elements.discovery_qps.value),
          tool_limits,
        });
        status.textContent = "限流配置已保存。";
      } catch (_error) {
        status.textContent = "保存限流配置失败。";
      }
    });
    panel.appendChild(save);
    panel.appendChild(status);
  }

  function protectionValue(value) {
    return value ? String(value) : "";
  }

  function readProtectionNumber(form, name) {
    const raw = form.elements[name].value.trim();
    if (!raw) return null;
    const value = Number(raw);
    if (!Number.isInteger(value) || value < 1) throw new Error("invalid_protection");
    return value;
  }

  async function renderProtection(panel, name) {
    panel.replaceChildren(el("p", { text: "正在读取后端熔断策略…" }));
    const server = await request("/mcp-admin/governance/servers/" + encodeURIComponent(name));
    const protection = server.protection || {};
    panel.replaceChildren();
    const form = el("form", { className: "mcp-gov-form" });
    form.appendChild(el("p", { text: "这里只配置该服务后端集群的熔断和摘除。留空表示不额外限制。" }));
    [
      ["max_connections", "最大连接数"],
      ["max_requests", "最大并发请求"],
      ["max_pending_requests", "最大等待请求"],
      ["consecutive_5xx", "连续 5xx 后摘除"],
      ["interval_seconds", "检测间隔（秒）"],
      ["ejection_seconds", "摘除时长（秒）"],
      ["route_timeout_seconds", "路由超时（秒）"],
    ].forEach(([field, label]) => {
      const input = el("input", { type: "number", name: field, min: "1", step: "1" });
      input.value = protectionValue(protection[field]);
      form.appendChild(el("label", { text: label }, [input]));
    });
    const save = el("button", { type: "submit", text: "保存熔断策略" });
    const status = el("p", { "data-status": "1" });
    form.appendChild(save);
    form.appendChild(status);
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      try {
        await send("/mcp-admin/governance/servers/" + encodeURIComponent(name), "PUT", {
          protection: {
            max_connections: readProtectionNumber(form, "max_connections"),
            max_requests: readProtectionNumber(form, "max_requests"),
            max_pending_requests: readProtectionNumber(form, "max_pending_requests"),
            consecutive_5xx: readProtectionNumber(form, "consecutive_5xx"),
            interval_seconds: readProtectionNumber(form, "interval_seconds"),
            ejection_seconds: readProtectionNumber(form, "ejection_seconds"),
            route_timeout_seconds: readProtectionNumber(form, "route_timeout_seconds"),
          },
        });
        status.textContent = "熔断策略已保存。";
      } catch (_error) {
        status.textContent = "保存熔断策略失败。";
      }
    });
    panel.appendChild(form);
  }

  function renameToolsTab(tabBar) {
    if (!tabBar) return;
    [...tabBar.querySelectorAll(".ant-tabs-tab")].forEach((tab) => {
      if (tab.dataset.mcpGovTab) return;
      const label = tab.textContent.trim();
      if (label !== "工具" && label !== "Tools") return;
      const btn = tab.querySelector("[role=tab]") || tab;
      btn.textContent = "工具权限";
    });
  }

  function ensureDetailTabs() {
    const name = currentServerName();
    if (!name) return;
    ensureStyles();
    hideAuthTab();
    const tabBar = findTabBar();
    renameToolsTab(tabBar);
    if (!tabBar || tabBar.dataset.mcpGovTabs === name) return;
    const host = tabBar.closest(".ant-tabs");
    if (!host) return;
    tabBar.dataset.mcpGovTabs = name;
    const openCustomTab = async (kind, tab, btn, render) => {
      host.querySelectorAll(".ant-tabs-tab").forEach((item) => item.classList.remove("ant-tabs-tab-active"));
      tab.classList.add("ant-tabs-tab-active");
      tabBar.querySelectorAll("[role=tab]").forEach((item) => item.setAttribute("aria-selected", "false"));
      btn.setAttribute("aria-selected", "true");
      tabBar.querySelectorAll(".ant-tabs-tab:not([data-mcp-gov-tab]) [role=tab]").forEach((item) => item.setAttribute("aria-selected", "false"));
      moveInkBar(tabBar, tab);
      let panel = host.querySelector("[data-mcp-gov-panel]");
      const native = host.querySelector(":scope > .ant-tabs-content-holder") || host.querySelector(".ant-tabs-content-holder");
      if (native) native.hidden = true;
      if (!panel) {
        panel = el("div", { className: "mcp-gov-panel", "data-mcp-gov-panel": "1" });
        host.appendChild(panel);
      }
      panel.hidden = false;
      panel.dataset.mcpGovKind = kind;
      try {
        await render(panel, name);
      } catch (_error) {
        panel.replaceChildren(el("p", { text: "无法读取该服务的治理配置。" }));
      }
    };
    [
      ["limits", "限流策略", renderLimits],
      ["protection", "熔断保护", renderProtection],
    ].forEach(([kind, label, render]) => {
      if ([...tabBar.querySelectorAll("[data-mcp-gov-tab]")].some((item) => item.dataset.mcpGovTab === kind)) return;
      const tab = el("div", { className: "ant-tabs-tab", "data-mcp-gov-tab": kind });
      const btn = el("div", { className: "ant-tabs-tab-btn", role: "tab", tabindex: "0", text: label });
      tab.appendChild(btn);
      const ink = tabBar.querySelector(".ant-tabs-ink-bar");
      if (ink) tabBar.insertBefore(tab, ink);
      else tabBar.appendChild(tab);
      btn.addEventListener("click", () => openCustomTab(kind, tab, btn, render));
      if (new URLSearchParams(location.search).get("tab") === kind) {
        openCustomTab(kind, tab, btn, render);
      }
    });
    tabBar.querySelectorAll(".ant-tabs-tab:not([data-mcp-gov-tab])").forEach((tab) => {
      tab.addEventListener("click", () => {
        const native = host.querySelector(":scope > .ant-tabs-content-holder") || host.querySelector(".ant-tabs-content-holder");
        const panel = host.querySelector("[data-mcp-gov-panel]");
        tabBar.querySelectorAll("[data-mcp-gov-tab]").forEach((item) => {
          item.classList.remove("ant-tabs-tab-active");
          const customBtn = item.querySelector("[role=tab]");
          if (customBtn) customBtn.setAttribute("aria-selected", "false");
        });
        tabBar.querySelectorAll(".ant-tabs-tab:not([data-mcp-gov-tab])").forEach((item) => {
          item.classList.toggle("ant-tabs-tab-active", item === tab);
        });
        tabBar.querySelectorAll(".ant-tabs-tab:not([data-mcp-gov-tab]) [role=tab]").forEach((item) => {
          item.setAttribute("aria-selected", item.closest(".ant-tabs-tab") === tab ? "true" : "false");
        });
        moveInkBar(tabBar, tab);
        if (native) native.hidden = false;
        if (panel) panel.hidden = true;
        if (["工具", "工具权限"].includes(tab.textContent.trim())) {
          attachDiscovery();
          attachToolRoles();
        }
      });
    });
    attachDiscovery();
    attachToolRoles();
  }

  const observer = new MutationObserver(() => {
    hideMcpConsumerAuth();
    hideAuthTab();
    ensureDetailTabs();
    attachDiscovery();
    attachToolRoles();
    attachCreateDiscovery();
  });
  observer.observe(document.documentElement, { childList: true, subtree: true });
  window.addEventListener("popstate", () => {
    hideMcpConsumerAuth();
    hideAuthTab();
    ensureDetailTabs();
    attachDiscovery();
    attachToolRoles();
    attachCreateDiscovery();
  });
  document.addEventListener("click", (event) => {
    if (event.target.closest && event.target.closest(".mcp-role-select")) return;
    document.querySelectorAll(".mcp-role-select-menu").forEach((item) => { item.hidden = true; });
    const button = event.target.closest && event.target.closest("button");
    const drawer = createDrawer();
    if (!button || !drawer || !drawer.contains(button)) return;
    if (!["确定", "确 定"].includes((button.textContent || "").replace(/\s+/g, ""))) return;
    const pending = {
      name: drawerFieldValue(drawer, "服务名称"),
      type: createServerType(drawer),
      entry: ((drawer.querySelector("[data-mcp-create-discovery] input[name=entry]") || {}).value || "").trim(),
      backend: ((drawer.querySelector("[data-mcp-create-discovery] input[name=backend]") || {}).value || "").trim(),
    };
    if (!pending.name) return;
    saveCreateCredentials(pending).catch(() => {
      window.alert("MCP 服务已提交。如果创建成功但发现凭据没有保存，请到该服务的工具页重新配置。");
    });
  });
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", () => {
    hideMcpConsumerAuth();
    hideAuthTab();
    ensureDetailTabs();
    attachDiscovery();
    attachToolRoles();
    attachCreateDiscovery();
  }, { once: true });
  else {
    hideMcpConsumerAuth();
    hideAuthTab();
    ensureDetailTabs();
    attachDiscovery();
    attachToolRoles();
    attachCreateDiscovery();
  }
})();
