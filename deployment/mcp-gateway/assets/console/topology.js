(function () {
  "use strict";

  var API = {
    servers: "/v1/mcpServer",
    serverDetail: function (name) {
      return "/v1/mcpServer/" + encodeURIComponent(name);
    },
    authorizedConsumers: function (name) {
      var query = new URLSearchParams({ mcpServerName: name });
      return "/v1/mcpServer/consumers?" + query.toString();
    },
    services: "/v1/services",
    serviceSources: "/v1/service-sources",
  };

  /* PURE_MODEL_START */
  function isNonNegativeInteger(value) {
    return Number.isInteger(value) && value >= 0;
  }

  function isNullableNonNegativeInteger(value) {
    return value === null || isNonNegativeInteger(value);
  }

  function readPaginatedPayload(payload) {
    if (!payload || payload.success !== true) {
      return { ok: false, reason: "api_failure" };
    }
    if (
      !Array.isArray(payload.data) ||
      !isNonNegativeInteger(payload.total) ||
      !isNullableNonNegativeInteger(payload.pageNum) ||
      !isNullableNonNegativeInteger(payload.pageSize) ||
      payload.total !== payload.data.length
    ) {
      return { ok: false, reason: "contract" };
    }
    return { ok: true, value: payload.data };
  }

  function readResourcePayload(payload) {
    if (!payload || payload.success !== true) {
      return { ok: false, reason: "api_failure" };
    }
    if (
      !payload.data ||
      typeof payload.data !== "object" ||
      Array.isArray(payload.data)
    ) {
      return { ok: false, reason: "contract" };
    }
    return { ok: true, value: payload.data };
  }

  function compactText(value) {
    return String(value || "")
      .replace(/\s+/g, "")
      .trim();
  }

  function hasExactCellText(cellTexts, name) {
    var expected = compactText(name);
    return Boolean(
      expected &&
        (cellTexts || []).some(function (text) {
          return compactText(text) === expected;
        })
    );
  }

  function scalarValue(raw) {
    var value = String(raw || "")
      .replace(/\s+#.*$/, "")
      .trim();
    if (
      value.length >= 2 &&
      ((value[0] === '"' && value[value.length - 1] === '"') ||
        (value[0] === "'" && value[value.length - 1] === "'"))
    ) {
      value = value.slice(1, -1);
    }
    return value.trim();
  }

  function parseToolNamesFromConfiguration(configuration) {
    if (!configuration) {
      return [];
    }
    if (typeof configuration === "object") {
      var objectTools = Array.isArray(configuration.tools)
        ? configuration.tools
        : [];
      return objectTools
        .map(function (tool) {
          return typeof tool === "string" ? tool : tool && tool.name;
        })
        .filter(Boolean);
    }

    var source = String(configuration);
    try {
      var parsed = JSON.parse(source);
      if (parsed && Array.isArray(parsed.tools)) {
        return parsed.tools
          .map(function (tool) {
            return typeof tool === "string" ? tool : tool && tool.name;
          })
          .filter(Boolean);
      }
    } catch (_error) {
      // The field is normally YAML. The focused parser below handles its tools sequence.
    }

    var lines = source.split(/\r?\n/);
    var toolsIndent = -1;
    var itemIndent = -1;
    var current = null;
    var names = [];

    function finishCurrent() {
      if (current && current.name) {
        names.push(current.name);
      }
      current = null;
    }

    for (var index = 0; index < lines.length; index += 1) {
      var line = lines[index];
      var trimmed = line.trim();
      if (!trimmed || trimmed[0] === "#") {
        continue;
      }
      var indent = line.search(/\S/);
      var toolsMatch = trimmed.match(/^tools\s*:\s*(.*)$/);
      if (toolsIndent < 0) {
        if (toolsMatch) {
          toolsIndent = indent;
          var inlineTools = toolsMatch[1].trim();
          if (inlineTools === "[]") {
            return [];
          }
        }
        continue;
      }

      if (
        !trimmed.startsWith("-") &&
        indent <= toolsIndent &&
        !/^tools\s*:/.test(trimmed)
      ) {
        break;
      }

      if (trimmed.startsWith("-")) {
        if (itemIndent < 0) {
          itemIndent = indent;
        }
        if (indent === itemIndent) {
          finishCurrent();
          current = { name: "" };
          var inlineName = trimmed.match(/^-\s*(?:\{\s*)?name\s*:\s*(.+?)\s*}?\s*$/);
          if (inlineName) {
            current.name = scalarValue(inlineName[1]);
          }
          continue;
        }
      }

      if (!current) {
        continue;
      }
      var nameMatch = trimmed.match(/^name\s*:\s*(.+)$/);
      if (nameMatch && !current.name) {
        current.name = scalarValue(nameMatch[1]);
        continue;
      }
    }
    finishCurrent();

    return names.filter(function (name, position) {
      return name && names.indexOf(name) === position;
    });
  }

  function normalizeConsumer(item) {
    if (typeof item === "string") {
      return item;
    }
    return item && (item.consumerName || item.name);
  }

  function normalizeBackendRelation(item) {
    if (typeof item === "string") {
      return { name: item, port: null };
    }
    return {
      name: item && item.name,
      port: item && item.port != null ? String(item.port) : null,
    };
  }

  function findRegisteredService(relation, registeredServices) {
    var normalized = normalizeBackendRelation(relation);
    if (!normalized.name) {
      return null;
    }
    var sameName = (registeredServices || []).filter(function (service) {
      return service && service.name === normalized.name;
    });
    if (normalized.port != null) {
      var exact = sameName.find(function (service) {
        return String(service.port) === normalized.port;
      });
      if (exact) {
        return exact;
      }
    }
    return sameName.length === 1 ? sameName[0] : null;
  }

  function findServiceSource(backendName, serviceSources) {
    var loweredName = String(backendName || "").toLowerCase();
    var suffixMatch = loweredName.match(/^(.+)\.(dns|static)$/);
    if (suffixMatch) {
      var derivedName = backendName.slice(0, -(suffixMatch[2].length + 1));
      var derived = (serviceSources || []).find(function (source) {
        return (
          source &&
          source.name === derivedName &&
          String(source.type || "").toLowerCase() === suffixMatch[2]
        );
      });
      if (derived) {
        return derived;
      }
    }
    return (
      (serviceSources || []).find(function (source) {
        return source && source.name === backendName;
      }) || null
    );
  }

  function buildTopologyModel(
    detail,
    registeredServices,
    authorizedConsumers,
    serviceSources
  ) {
    var service = detail || {};
    var tools = Array.isArray(service.tools)
      ? service.tools
          .map(function (tool) {
            return typeof tool === "string" ? tool : tool && tool.name;
          })
          .filter(Boolean)
      : parseToolNamesFromConfiguration(service.rawConfigurations);
    var consumers = (authorizedConsumers || [])
      .map(normalizeConsumer)
      .filter(Boolean);
    var backends = (service.services || []).map(function (relation) {
      var normalized = normalizeBackendRelation(relation);
      var registered = findRegisteredService(normalized, registeredServices || []);
      var source = findServiceSource(normalized.name, serviceSources || []);
      return {
        name: normalized.name || "未命名后端",
        port: normalized.port || (registered && registered.port),
        registered: Boolean(registered),
        source: source,
        endpoints:
          registered && Array.isArray(registered.endpoints)
            ? registered.endpoints
            : registered && registered.domain
              ? [registered.domain]
              : [],
      };
    });

    return {
      service: service,
      tools: tools.filter(function (name, position) {
        return tools.indexOf(name) === position;
      }),
      consumers: consumers.filter(function (name, position) {
        return consumers.indexOf(name) === position;
      }),
      backends: backends,
    };
  }

  function detailHref(name, drawer, tab) {
    var params = new URLSearchParams({ name: name });
    if (drawer) {
      params.set("drawer", drawer);
    }
    if (tab) {
      params.set("tab", tab);
    }
    return "/mcp/detail?" + params.toString();
  }

  function consumerHref(name) {
    return (
      "/consumer?" +
      new URLSearchParams({ name: name, drawer: "edit" }).toString()
    );
  }

  function serviceSourceHref(name) {
    return (
      "/service-source?" +
      new URLSearchParams({ name: name, drawer: "edit" }).toString()
    );
  }

  function backendHref(backend) {
    if (backend && backend.source && backend.source.name) {
      return serviceSourceHref(backend.source.name);
    }
    return (
      "/service?" +
      new URLSearchParams({ name: backend && backend.name }).toString()
    );
  }

  function auditHref(name) {
    return (
      "/mcp-audit.html?" + new URLSearchParams({ service: name }).toString()
    );
  }
  /* PURE_MODEL_END */

  var TYPE_LABELS = {
    OPEN_API: "OpenAPI",
    DATABASE: "数据库",
    DIRECT_ROUTE: "直连 MCP",
  };

  var state = {
    servers: [],
    selectedName: "",
    services: [],
    servicesError: null,
    serviceSources: [],
    serviceSourcesError: null,
    loadGeneration: 0,
    detailController: null,
    resizeObserver: null,
    lastRefreshAt: 0,
    focusSelectedTabAfterLoad: false,
  };

  function errorMessage(error) {
    if (error && error.name === "AbortError") {
      return "";
    }
    if (error && error.reason === "api_failure") {
      return "管理接口返回 HTTP 200，但响应标记为失败，已拒绝使用该结果。";
    }
    if (error && error.reason === "contract") {
      return "管理接口返回了不符合当前 Console 合同的数据，已停止展示。";
    }
    if (!error || !error.status) {
      return "无法连接管理接口，请检查本地 Console 服务后重试。";
    }
    if (error.status === 401) {
      return "登录状态已失效，当前账号无权读取 MCP 配置。";
    }
    if (error.status === 403) {
      return "当前账号无权读取这项 MCP 配置。";
    }
    if (error.status === 404) {
      return "配置已不存在，可能已被其他用户删除或撤回。";
    }
    if (error.status >= 500) {
      return "管理接口暂时不可用（HTTP " + error.status + "）。";
    }
    return "读取配置失败（HTTP " + error.status + "）。";
  }

  function makeApiError(path, status, reason) {
    var error = new Error("API request failed");
    error.name = "TopologyApiError";
    error.path = path;
    error.status = status;
    error.reason = reason || "";
    return error;
  }

  async function requestJson(path, signal, contract) {
    var headers = { Accept: "application/json" };
    try {
      // Match the pinned Console client, which uses the same-origin token header.
      var token = window.localStorage.getItem("token");
      if (token) {
        headers.Authorization = token;
      }
    } catch (_storageError) {
      // A blocked storage API leaves same-origin cookie authentication available.
    }

    var separator = path.indexOf("?") >= 0 ? "&" : "?";
    var response;
    try {
      response = await fetch(path + separator + "_=" + Date.now(), {
        method: "GET",
        credentials: "same-origin",
        cache: "no-store",
        headers: headers,
        signal: signal,
      });
    } catch (error) {
      if (error && error.name === "AbortError") {
        throw error;
      }
      throw makeApiError(path, 0);
    }
    if (!response.ok) {
      throw makeApiError(path, response.status);
    }
    if (response.status === 204) {
      throw makeApiError(path, response.status, "contract");
    }
    var text = await response.text();
    if (!text) {
      throw makeApiError(path, response.status, "contract");
    }
    try {
      var payload = JSON.parse(text);
      var parsed =
        contract === "paginated"
          ? readPaginatedPayload(payload)
          : readResourcePayload(payload);
      if (!parsed.ok) {
        throw makeApiError(path, response.status, parsed.reason);
      }
      return parsed.value;
    } catch (_parseError) {
      if (_parseError && _parseError.name === "TopologyApiError") {
        throw _parseError;
      }
      throw makeApiError(path, response.status, "contract");
    }
  }

  function escapeHtml(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function displayValue(value, fallback) {
    return value == null || value === "" ? fallback : String(value);
  }

  function renderFatal(title, message, options) {
    var root = document.getElementById("topology");
    if (!root) {
      return;
    }
    var safeMessage = escapeHtml(message);
    var action = "";
    if (options && options.login) {
      var redirect =
        window.location.pathname + window.location.search + window.location.hash;
      action =
        '<a class="mcp-topology-button mcp-topology-button--primary" href="/login?redirect=' +
        encodeURIComponent(redirect) +
        '">重新登录</a>';
    } else if (options && options.retry) {
      action =
        '<button class="mcp-topology-button mcp-topology-button--primary" type="button" data-topology-retry>重试</button>';
    }
    root.setAttribute("aria-busy", "false");
    root.innerHTML =
      '<section class="mcp-topology-shell">' +
      '<header class="mcp-topology-heading"><h1>配置拓扑</h1>' +
      '<a class="mcp-topology-button" href="/mcp/list">返回 MCP 管理</a></header>' +
      '<div class="mcp-topology-fatal" role="alert">' +
      "<h2>" +
      escapeHtml(title) +
      "</h2>" +
      "<p>" +
      safeMessage +
      "</p>" +
      '<div class="mcp-topology-fatal-actions">' +
      action +
      "</div></div></section>";
    var retry = root.querySelector("[data-topology-retry]");
    if (retry) {
      retry.addEventListener("click", refreshTopology);
    }
  }

  function renderLoading() {
    var root = document.getElementById("topology");
    if (!root) {
      return;
    }
    root.setAttribute("aria-busy", "true");
    root.innerHTML =
      '<section class="mcp-topology-shell">' +
      '<header class="mcp-topology-heading">' +
      "<h1>配置拓扑</h1>" +
      "</header>" +
      '<div class="mcp-topology-status" role="status" aria-live="polite">' +
      '<span class="mcp-topology-spinner" aria-hidden="true"></span>正在同步当前配置…</div>' +
      '<div class="mcp-topology-skeleton" aria-hidden="true">' +
      "<span></span><span></span><span></span><span></span><span></span>" +
      "</div></section>";
  }

  function serviceTabMarkup(server, selectedName) {
    var name = server && server.name ? String(server.name) : "";
    if (!name) {
      return "";
    }
    var selected = name === selectedName;
    var type = TYPE_LABELS[server.type] || displayValue(server.type, "MCP");
    return (
      '<button type="button" role="tab" class="mcp-topology-service-tab' +
      (selected ? " is-selected" : "") +
      '" aria-selected="' +
      (selected ? "true" : "false") +
      '" tabindex="' +
      (selected ? "0" : "-1") +
      '" data-service-name="' +
      escapeHtml(name) +
      '"><span>' +
      escapeHtml(name) +
      "</span><small>" +
      escapeHtml(type) +
      "</small></button>"
    );
  }

  function emptyNode(title, detail, options) {
    var settings = options || {};
    var tag = settings.href ? "a" : "div";
    var attributes = settings.href
      ? ' href="' + escapeHtml(settings.href) + '"'
      : "";
    return (
      "<" +
      tag +
      ' class="mcp-topology-empty-node' +
      (settings.modifier ? " " + settings.modifier : "") +
      (settings.href ? " is-action" : "") +
      '"' +
      attributes +
      "><strong>" +
      escapeHtml(title) +
      "</strong><span>" +
      escapeHtml(detail) +
      "</span>" +
      (settings.action
        ? '<span class="mcp-topology-empty-action">' +
          escapeHtml(settings.action) +
          "</span>"
        : "") +
      "</" +
      tag +
      ">"
    );
  }

  function consumerNode(name) {
    return (
      '<a class="mcp-topology-node mcp-topology-node--consumer" data-connect-target="service" href="' +
      escapeHtml(consumerHref(name)) +
      '" aria-label="编辑消费者 ' +
      escapeHtml(name) +
      '"><span class="mcp-topology-node-kicker">消费者</span><strong>' +
      escapeHtml(name) +
      '</strong><span class="mcp-topology-node-foot">已授权 · 打开编辑</span></a>'
    );
  }

  function backendNode(backend, context) {
    var detail;
    if (backend.registered) {
      detail = backend.endpoints.length
        ? backend.endpoints.join(" · ")
        : "已登记到当前服务列表";
    } else if (context.servicesError) {
      detail = "后端清单读取失败，关系仍来自当前 MCP 配置";
    } else {
      detail = "当前服务列表中未找到同名后端";
    }
    if (backend.port) {
      detail += " · 端口 " + backend.port;
    }
    if (backend.source) {
      detail =
        backend.source.internal || backend.source.builtIn
          ? "来源 " +
            backend.source.name +
            " 为内置或内部项，原生页面不提供编辑"
          : "来源 " + backend.source.name + " · 打开编辑";
    } else if (context.serviceSourcesError) {
      detail = "来源清单读取失败，暂时打开后端服务列表";
    } else if (backend.registered) {
      detail += " · 未找到可映射来源";
    }
    var sourceLabel = backend.source
      ? backend.source.internal || backend.source.builtIn
        ? " · 来源只读"
        : " · 来源可编辑"
      : "";
    return (
      '<a class="mcp-topology-node mcp-topology-node--backend' +
      (backend.registered ? "" : " is-unresolved") +
      '" data-connect-source="service" href="' +
      escapeHtml(backendHref(backend)) +
      '" aria-label="打开后端来源 ' +
      escapeHtml(backend.name) +
      '"><span class="mcp-topology-node-kicker">后端服务' +
      (backend.registered ? "" : " · 未确认") +
      sourceLabel +
      "</span><strong>" +
      escapeHtml(backend.name) +
      '</strong><span class="mcp-topology-node-foot">' +
      escapeHtml(detail) +
      "</span></a>"
    );
  }

  function toolNode(toolName, serviceName) {
    return (
      '<a class="mcp-topology-node mcp-topology-node--tool" data-connect-source="service" href="' +
      escapeHtml(toolDetailHref(serviceName)) +
      '" aria-label="编辑 MCP 工具 ' +
      escapeHtml(toolName) +
      '"><span class="mcp-topology-node-kicker">工具</span><strong>' +
      escapeHtml(toolName) +
      '</strong><span class="mcp-topology-node-foot">打开工具配置</span></a>'
    );
  }

  function toolDetailHref(serviceName) {
    return detailHref(serviceName, "tools", "tools");
  }

  function renderTopology(server, model, context) {
    var root = document.getElementById("topology");
    if (!root) {
      return;
    }
    var name = displayValue(server.name, "未命名 MCP 服务");
    var type = TYPE_LABELS[server.type] || displayValue(server.type, "MCP");
    var tabs = state.servers
      .map(function (item) {
        return serviceTabMarkup(item, name);
      })
      .join("");
    var consumers = model.consumers
      .map(function (consumerName) {
        return consumerNode(consumerName);
      })
      .join("");
    if (!consumers) {
      consumers = emptyNode(
        context.consumerError
          ? "消费者关系不可用"
          : server.consumerAuthInfo && server.consumerAuthInfo.enable === false
            ? "未开启消费者认证"
            : "尚未授权消费者",
        context.consumerError
          ? errorMessage(context.consumerError)
          : "可在服务详情的消费者认证页签中配置",
        {
          modifier: "mcp-topology-empty-node--warning",
          href: "/consumer?create=1",
          action: "创建消费者 →",
        }
      );
    }

    var tools = model.tools
      .map(function (toolName) {
        return toolNode(toolName, name);
      })
      .join("");
    if (!tools) {
      tools = emptyNode(
        "当前配置中未解析到工具",
        "服务类型为 " + type + "，可打开工具配置检查",
        {
          href: toolDetailHref(name),
          action: "打开工具配置 →",
        }
      );
    }

    var backends = model.backends
      .map(function (backend) {
        return backendNode(backend, context);
      })
      .join("");
    if (!backends) {
      backends = emptyNode(
        "未关联后端",
        "当前 MCP 服务没有再关联上游服务",
        {
          modifier: "mcp-topology-empty-node--warning",
          href: "/service-source?create=1",
          action: "创建服务来源 →",
        }
      );
    }

    var notices = [];
    if (context.servicesError) {
      notices.push("后端清单读取失败：" + errorMessage(context.servicesError));
    }
    if (context.consumerError) {
      notices.push("消费者授权读取失败：" + errorMessage(context.consumerError));
    }
    if (context.serviceSourcesError) {
      notices.push("服务来源读取失败：" + errorMessage(context.serviceSourcesError));
    }
    var noticeMarkup = notices.length
      ? '<div class="mcp-topology-notices" role="alert">' +
        notices
          .map(function (notice) {
            return "<p>" + escapeHtml(notice) + "</p>";
          })
          .join("") +
        "</div>"
      : "";

    var relationshipSummary =
      "服务 " +
      name +
      " 关联 " +
      model.consumers.length +
      " 个消费者、" +
      model.tools.length +
      " 个工具和 " +
      model.backends.length +
      " 个后端。";

    root.setAttribute("aria-busy", "false");
    root.innerHTML =
      '<section class="mcp-topology-shell">' +
      '<header class="mcp-topology-heading">' +
      "<h1>配置拓扑</h1>" +
      '<div class="mcp-topology-toolbar">' +
      '<a class="mcp-topology-audit-link" href="' +
      escapeHtml(auditHref(name)) +
      '">查看该服务审计<span aria-hidden="true">→</span></a>' +
      '<button class="mcp-topology-button" type="button" data-topology-refresh>重新读取</button>' +
      "</div></header>" +
      '<div class="mcp-topology-service-nav" aria-label="选择 MCP 服务">' +
      '<span class="mcp-topology-nav-label">当前服务</span>' +
      '<div class="mcp-topology-service-tabs" role="tablist" aria-label="MCP 服务">' +
      tabs +
      "</div></div>" +
      '<div class="mcp-topology-status" role="status" aria-live="polite">' +
      '<span class="mcp-topology-status-dot' +
      (notices.length ? " is-partial" : "") +
      '" aria-hidden="true"></span>' +
      escapeHtml(
        notices.length
          ? "已读取可访问部分，部分关系需要重试。"
          : "配置已同步 · " +
              model.consumers.length +
              " 个消费者 · " +
              model.tools.length +
              " 个工具 · " +
              model.backends.length +
              " 个后端"
      ) +
      "</div>" +
      noticeMarkup +
      '<div class="mcp-topology-canvas" role="tabpanel" aria-label="' +
      escapeHtml(name) +
      ' 配置关系">' +
      '<svg class="mcp-topology-connectors" aria-hidden="true"></svg>' +
      '<section class="mcp-topology-tier mcp-topology-tier--consumers" aria-labelledby="topology-consumers-title">' +
      '<div class="mcp-topology-tier-heading"><h2 id="topology-consumers-title">消费者</h2></div>' +
      '<div class="mcp-topology-node-stack">' +
      consumers +
      "</div></section>" +
      '<section class="mcp-topology-tier mcp-topology-tier--service" aria-labelledby="topology-service-title">' +
      '<div class="mcp-topology-tier-heading"><h2 id="topology-service-title">MCP 服务</h2></div>' +
      '<article class="mcp-topology-service-card" data-connect-target="source">' +
      '<div class="mcp-topology-service-card-top"><span class="mcp-topology-type">' +
      escapeHtml(type) +
      '</span><span class="mcp-topology-auth">' +
      (server.consumerAuthInfo && server.consumerAuthInfo.enable
        ? "Key Auth"
        : "认证未启用") +
      "</span></div>" +
      "<h3>" +
      escapeHtml(name) +
      "</h3><p>" +
      escapeHtml(displayValue(server.description, "暂无描述")) +
      '</p><div class="mcp-topology-service-actions">' +
      '<a class="mcp-topology-node-action" href="' +
      escapeHtml(detailHref(name, "edit", "config")) +
      '">编辑服务</a>' +
      '<a class="mcp-topology-node-action mcp-topology-node-action--quiet" href="' +
      escapeHtml(detailHref(name)) +
      '">查看详情</a>' +
      "</div></article></section>" +
      '<section class="mcp-topology-tier mcp-topology-tier--outputs" aria-label="服务关联配置">' +
      '<section class="mcp-topology-output-group" aria-labelledby="topology-tools-title">' +
      '<div class="mcp-topology-tier-heading"><h2 id="topology-tools-title">工具</h2></div>' +
      '<div class="mcp-topology-node-stack">' +
      tools +
      "</div></section>" +
      '<section class="mcp-topology-output-group" aria-labelledby="topology-backends-title">' +
      '<div class="mcp-topology-tier-heading"><h2 id="topology-backends-title">后端服务</h2></div>' +
      '<div class="mcp-topology-node-stack">' +
      backends +
      "</div></section></section>" +
      "</div>" +
      '<p class="mcp-topology-sr-only">' +
      escapeHtml(relationshipSummary) +
      "</p>" +
      "</section>";

    bindTopologyEvents();
    if (state.focusSelectedTabAfterLoad) {
      var selectedTab = root.querySelector(
        '.mcp-topology-service-tab[aria-selected="true"]'
      );
      if (selectedTab) {
        selectedTab.focus();
      }
      state.focusSelectedTabAfterLoad = false;
    }
    if (state.resizeObserver) {
      state.resizeObserver.disconnect();
    }
    var canvas = root.querySelector(".mcp-topology-canvas");
    if (canvas && typeof ResizeObserver === "function") {
      state.resizeObserver = new ResizeObserver(drawConnectors);
      state.resizeObserver.observe(canvas);
    }
    window.requestAnimationFrame(drawConnectors);
  }

  function bindTopologyEvents() {
    var root = document.getElementById("topology");
    if (!root) {
      return;
    }
    var refresh = root.querySelector("[data-topology-refresh]");
    if (refresh) {
      refresh.addEventListener("click", refreshTopology);
    }
    var tabs = Array.prototype.slice.call(
      root.querySelectorAll(".mcp-topology-service-tab")
    );
    tabs.forEach(function (tab, index) {
      tab.addEventListener("click", function () {
        selectService(tab.getAttribute("data-service-name"));
      });
      tab.addEventListener("keydown", function (event) {
        if (
          event.key !== "ArrowRight" &&
          event.key !== "ArrowLeft" &&
          event.key !== "Home" &&
          event.key !== "End"
        ) {
          return;
        }
        event.preventDefault();
        var nextIndex = index;
        if (event.key === "ArrowRight") {
          nextIndex = (index + 1) % tabs.length;
        } else if (event.key === "ArrowLeft") {
          nextIndex = (index - 1 + tabs.length) % tabs.length;
        } else if (event.key === "Home") {
          nextIndex = 0;
        } else if (event.key === "End") {
          nextIndex = tabs.length - 1;
        }
        tabs[nextIndex].focus();
        tabs[nextIndex].click();
      });
    });
  }

  function drawConnectors() {
    var canvas = document.querySelector("#topology .mcp-topology-canvas");
    if (!canvas) {
      return;
    }
    var svg = canvas.querySelector(".mcp-topology-connectors");
    if (!svg) {
      return;
    }
    var box = canvas.getBoundingClientRect();
    if (!box.width || !box.height) {
      return;
    }
    svg.setAttribute("viewBox", "0 0 " + box.width + " " + box.height);
    while (svg.firstChild) {
      svg.removeChild(svg.firstChild);
    }
    var service = canvas.querySelector('[data-connect-target="source"]');
    if (!service) {
      return;
    }
    var serviceBox = service.getBoundingClientRect();
    var targets = Array.prototype.slice.call(
      canvas.querySelectorAll(
        '[data-connect-target="service"], [data-connect-source="service"]'
      )
    );
    targets.forEach(function (target) {
      var targetBox = target.getBoundingClientRect();
      var fromLeft = targetBox.left > serviceBox.right;
      var fromTop = targetBox.top > serviceBox.bottom;
      var x1;
      var y1;
      var x2;
      var y2;
      var path;
      if (fromLeft) {
        x1 = serviceBox.right - box.left;
        y1 = serviceBox.top + serviceBox.height / 2 - box.top;
        x2 = targetBox.left - box.left;
        y2 = targetBox.top + targetBox.height / 2 - box.top;
        path =
          "M " +
          x1 +
          " " +
          y1 +
          " C " +
          (x1 + 42) +
          " " +
          y1 +
          ", " +
          (x2 - 42) +
          " " +
          y2 +
          ", " +
          x2 +
          " " +
          y2;
      } else if (targetBox.right < serviceBox.left) {
        x1 = targetBox.right - box.left;
        y1 = targetBox.top + targetBox.height / 2 - box.top;
        x2 = serviceBox.left - box.left;
        y2 = serviceBox.top + serviceBox.height / 2 - box.top;
        path =
          "M " +
          x1 +
          " " +
          y1 +
          " C " +
          (x1 + 36) +
          " " +
          y1 +
          ", " +
          (x2 - 36) +
          " " +
          y2 +
          ", " +
          x2 +
          " " +
          y2;
      } else if (fromTop) {
        x1 = serviceBox.left + serviceBox.width / 2 - box.left;
        y1 = serviceBox.bottom - box.top;
        x2 = targetBox.left + targetBox.width / 2 - box.left;
        y2 = targetBox.top - box.top;
        path =
          "M " +
          x1 +
          " " +
          y1 +
          " C " +
          x1 +
          " " +
          (y1 + 34) +
          ", " +
          x2 +
          " " +
          (y2 - 34) +
          ", " +
          x2 +
          " " +
          y2;
      } else {
        return;
      }
      var line = document.createElementNS("http://www.w3.org/2000/svg", "path");
      line.setAttribute("d", path);
      line.setAttribute(
        "class",
        "mcp-topology-connector" +
          (target.classList.contains("is-unresolved") ? " is-unresolved" : "")
      );
      svg.appendChild(line);
      var dot = document.createElementNS("http://www.w3.org/2000/svg", "circle");
      dot.setAttribute("cx", String(x2));
      dot.setAttribute("cy", String(y2));
      dot.setAttribute("r", "3");
      dot.setAttribute(
        "class",
        "mcp-topology-connector-dot" +
          (target.classList.contains("is-unresolved") ? " is-unresolved" : "")
      );
      svg.appendChild(dot);
    });
  }

  function currentSelectedName() {
    var query = new URLSearchParams(window.location.search);
    return query.get("service") || "";
  }

  function updateSelectedQuery(name) {
    var url = new URL(window.location.href);
    if (name) {
      url.searchParams.set("service", name);
    } else {
      url.searchParams.delete("service");
    }
    window.history.replaceState(window.history.state, "", url);
  }

  async function loadTopology() {
    var generation = state.loadGeneration + 1;
    state.loadGeneration = generation;
    if (state.detailController) {
      state.detailController.abort();
      state.detailController = null;
    }
    renderLoading();
    state.lastRefreshAt = Date.now();

    var results;
    try {
      results = await Promise.allSettled([
        requestJson(API.servers, undefined, "paginated"),
        requestJson(API.services, undefined, "paginated"),
        requestJson(API.serviceSources, undefined, "paginated"),
      ]);
    } catch (error) {
      if (generation !== state.loadGeneration) {
        return;
      }
      renderTopologyError(error);
      return;
    }
    if (generation !== state.loadGeneration) {
      return;
    }
    if (results[0].status === "rejected") {
      renderTopologyError(results[0].reason);
      return;
    }

    state.servers = results[0].value.filter(function (server) {
      return server && server.name;
    });
    state.services =
      results[1].status === "fulfilled" ? results[1].value : [];
    state.servicesError =
      results[1].status === "rejected" ? results[1].reason : null;
    state.serviceSources =
      results[2].status === "fulfilled" ? results[2].value : [];
    state.serviceSourcesError =
      results[2].status === "rejected" ? results[2].reason : null;

    if (!state.servers.length) {
      renderEmpty();
      return;
    }

    var requested = currentSelectedName();
    var selected =
      state.servers.find(function (server) {
        return server.name === requested;
      }) || state.servers[0];
    state.selectedName = selected.name;
    updateSelectedQuery(selected.name);
    await loadService(selected.name, generation);
  }

  async function loadService(name, generation) {
    if (state.detailController) {
      state.detailController.abort();
    }
    var controller = new AbortController();
    state.detailController = controller;
    renderLoadingForService(name);
    var detailResults = await Promise.allSettled([
      requestJson(API.serverDetail(name), controller.signal, "resource"),
      requestJson(
        API.authorizedConsumers(name),
        controller.signal,
        "paginated"
      ),
    ]);
    if (generation !== state.loadGeneration || controller.signal.aborted) {
      return;
    }
    if (detailResults[0].status === "rejected") {
      renderTopologyError(detailResults[0].reason, name);
      return;
    }
    var detail = detailResults[0].value;
    if (!detail || typeof detail !== "object") {
      renderTopologyError(makeApiError(API.serverDetail(name), 404), name);
      return;
    }
    var authorized =
      detailResults[1].status === "fulfilled"
        ? detailResults[1].value
        : [];
    var model = buildTopologyModel(
      detail,
      state.services,
      authorized,
      state.serviceSources
    );
    renderTopology(detail, model, {
      servicesError: state.servicesError,
      serviceSourcesError: state.serviceSourcesError,
      consumerError:
        detailResults[1].status === "rejected"
          ? detailResults[1].reason
          : null,
    });
    state.selectedName = name;
    updateSelectedQuery(name);
  }

  function renderLoadingForService(name) {
    var root = document.getElementById("topology");
    if (!root) {
      return;
    }
    root.setAttribute("aria-busy", "true");
    var tabs = state.servers
      .map(function (item) {
        return serviceTabMarkup(item, name);
      })
      .join("");
    root.innerHTML =
      '<section class="mcp-topology-shell"><header class="mcp-topology-heading">' +
      "<h1>配置拓扑</h1></header>" +
      '<div class="mcp-topology-service-nav" aria-label="选择 MCP 服务">' +
      '<span class="mcp-topology-nav-label">当前服务</span>' +
      '<div class="mcp-topology-service-tabs" role="tablist">' +
      tabs +
      "</div></div>" +
      '<div class="mcp-topology-status" role="status" aria-live="polite">' +
      '<span class="mcp-topology-spinner" aria-hidden="true"></span>正在读取 ' +
      escapeHtml(name) +
      "…</div>" +
      '<div class="mcp-topology-skeleton" aria-hidden="true">' +
      "<span></span><span></span><span></span><span></span><span></span>" +
      "</div></section>";
    bindTopologyEvents();
  }

  function renderTopologyError(error, name) {
    var message = errorMessage(error);
    if (error && error.status === 401) {
      renderFatal("无法读取 MCP 配置", message, { login: true });
    } else if (error && error.status === 403) {
      renderFatal(
        "无权读取 MCP 配置",
        "当前账号没有 MCP 配置读取权限。请联系管理员授予权限，或切换到有权限的管理员账号。",
        { retry: true }
      );
    } else {
      renderFatal(
        name ? "服务配置读取失败" : "MCP 配置读取失败",
        message,
        { retry: true }
      );
    }
  }

  function renderEmpty() {
    var root = document.getElementById("topology");
    if (!root) {
      return;
    }
    root.setAttribute("aria-busy", "false");
    root.innerHTML =
      '<section class="mcp-topology-shell"><header class="mcp-topology-heading">' +
      "<h1>配置拓扑</h1>" +
      '<button class="mcp-topology-button" type="button" data-topology-refresh>重新读取</button>' +
      '</header><div class="mcp-topology-empty-state">' +
      '<div role="status"><strong>暂无 MCP 服务</strong></div>' +
      '<div class="mcp-topology-create-grid">' +
      '<a class="mcp-topology-create-card" href="/service-source?create=1"><strong>创建服务来源</strong><small>登记后端来源</small></a>' +
      '<a class="mcp-topology-create-card" href="/consumer?create=1"><strong>创建消费者</strong><small>配置访问授权</small></a>' +
      '<a class="mcp-topology-create-card" href="/mcp/list?create=1"><strong>创建 MCP 服务</strong><small>选择来源和消费者</small></a>' +
      '<a class="mcp-topology-create-card" href="/mcp/list?create=1"><strong>创建服务后配置工具</strong><small>工具依附 MCP 服务</small></a>' +
      "</div></div></section>";
    var refresh = root.querySelector("[data-topology-refresh]");
    if (refresh) {
      refresh.addEventListener("click", refreshTopology);
    }
  }

  function selectService(name) {
    if (!name || name === state.selectedName) {
      return;
    }
    state.selectedName = name;
    state.focusSelectedTabAfterLoad = true;
    updateSelectedQuery(name);
    loadService(name, state.loadGeneration);
  }

  function refreshTopology() {
    state.lastRefreshAt = Date.now();
    loadTopology();
  }

  function isTopologyPage() {
    return Boolean(document.getElementById("topology"));
  }

  function initializeTopologyPage() {
    if (!isTopologyPage()) {
      return;
    }
    window.addEventListener("resize", drawConnectors);
    window.addEventListener("pageshow", function (event) {
      if (isTopologyPage() && (event.persisted || !state.lastRefreshAt)) {
        refreshTopology();
      }
    });
    window.addEventListener("focus", function () {
      if (
        isTopologyPage() &&
        document.visibilityState === "visible" &&
        Date.now() - state.lastRefreshAt > 3000
      ) {
        refreshTopology();
      }
    });
    document.addEventListener("visibilitychange", function () {
      if (
        document.visibilityState === "visible" &&
        Date.now() - state.lastRefreshAt > 3000
      ) {
        refreshTopology();
      }
    });
    refreshTopology();
  }

  function waitFor(match, timeout) {
    return new Promise(function (resolve) {
      var finished = false;
      var observer;
      var timer;
      var poll;

      function finish(value) {
        if (finished) {
          return;
        }
        finished = true;
        if (observer) {
          observer.disconnect();
        }
        clearTimeout(timer);
        clearInterval(poll);
        resolve(value);
      }

      function check() {
        var found = match();
        if (found) {
          finish(found);
        }
      }

      var initial = match();
      if (initial) {
        resolve(initial);
        return;
      }
      observer = new MutationObserver(check);
      observer.observe(document.documentElement, {
        attributes: true,
        attributeFilter: [
          "aria-disabled",
          "aria-selected",
          "class",
          "disabled",
          "hidden",
          "style",
        ],
        childList: true,
        subtree: true,
      });
      poll = window.setInterval(check, 100);
      timer = window.setTimeout(function () {
        finish(null);
      }, timeout || 8000);
    });
  }

  function normalizedText(element) {
    return element ? String(element.textContent || "").replace(/\s+/g, "").trim() : "";
  }

  function isVisible(element) {
    return Boolean(
      element &&
        element.isConnected &&
        (element.offsetWidth ||
          element.offsetHeight ||
          element.getClientRects().length)
    );
  }

  function findClickableByText(labels, container, enabledOnly, visibleOnly) {
    var scope = container || document;
    var candidates = Array.prototype.slice.call(
      scope.querySelectorAll('button, a, [role="button"], [role="tab"]')
    );
    return (
      candidates.find(function (element) {
        if (visibleOnly && !isVisible(element)) {
          return false;
        }
        if (
          enabledOnly &&
          (element.disabled ||
            element.matches(":disabled") ||
            element.closest('[aria-disabled="true"]'))
        ) {
          return false;
        }
        var text = normalizedText(element);
        return labels.some(function (label) {
          return text === String(label).replace(/\s+/g, "");
        });
      }) || null
    );
  }

  function setNativeInputValue(input, value) {
    var prototype =
      input instanceof HTMLTextAreaElement
        ? HTMLTextAreaElement.prototype
        : HTMLInputElement.prototype;
    var setter = Object.getOwnPropertyDescriptor(prototype, "value");
    if (setter && setter.set) {
      setter.set.call(input, value);
    } else {
      input.value = value;
    }
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.dispatchEvent(new Event("change", { bubbles: true }));
  }

  function showRouteHint(message) {
    var id = "mcp-topology-route-hint";
    var existing = document.getElementById(id);
    if (existing) {
      existing.textContent = message;
      return;
    }
    var hint = document.createElement("div");
    hint.id = id;
    hint.className = "mcp-topology-route-hint";
    hint.setAttribute("role", "status");
    hint.setAttribute("aria-live", "polite");
    hint.textContent = message;
    document.body.appendChild(hint);
  }

  async function openMCPDrawerFromQuery() {
    var query = new URLSearchParams(window.location.search);
    var drawer = query.get("drawer");
    if (!drawer) {
      return;
    }
    var tabLabels = {
      config: ["基本信息", "Basic Information"],
      tools: ["工具", "Tools"],
      auth: ["消费者认证", "Consumer Authentication"],
    };
    var tabKey =
      query.get("tab") || (drawer === "tools" ? "tools" : "config");
    var tabs = tabLabels[tabKey] || [];
    if (tabs.length) {
      var contentScope = document.querySelector("main") || document;
      var tab = await waitFor(
        function () {
          return findClickableByText(tabs, contentScope, false, true);
        },
        7000
      );
      if (tab) {
        tab.click();
        await waitFor(
          function () {
            return (
              tab.getAttribute("aria-selected") === "true" ||
              tab.classList.contains("ant-tabs-tab-active") ||
              tab.closest(".ant-tabs-tab-active")
            );
          },
          3000
        );
      }
    }
    var labels =
      drawer === "tools"
        ? ["编辑工具", "Edit Tool"]
        : ["编辑", "Edit"];
    var button = await waitFor(
      function () {
        return findClickableByText(
          labels,
          document.querySelector("main") || document,
          true,
          true
        );
      },
      7000
    );
    if (button) {
      button.click();
      return;
    }
    showRouteHint(
      drawer === "tools"
        ? "已打开服务详情，但未能自动打开工具编辑器。请确认工具配置已加载。"
        : "已打开服务详情，但未能自动打开编辑抽屉。请确认当前账号有编辑权限。"
    );
  }

  function findTableRowByName(name, nameCellIndex) {
    return Array.prototype.slice
      .call(document.querySelectorAll("tbody tr"))
      .find(function (row) {
        var cells = row.cells
          ? Array.prototype.slice.call(row.cells)
          : Array.prototype.slice.call(row.querySelectorAll("td, th"));
        var nameCell = cells[nameCellIndex];
        return hasExactCellText(
          nameCell ? [nameCell.textContent] : [],
          name
        );
      });
  }

  async function openTableEditorFromQuery(options) {
    var query = new URLSearchParams(window.location.search);
    if (query.get("drawer") !== "edit") {
      return;
    }
    var name = query.get("name");
    if (!name) {
      return;
    }
    var row = findTableRowByName(name, options.nameCellIndex);
    if (!row) {
      if (options.searchPattern) {
        var search =
          document.querySelector("#keyword") ||
          Array.prototype.slice
            .call(document.querySelectorAll("input"))
            .find(function (input) {
              return options.searchPattern.test(
                String(
                  input.placeholder || input.getAttribute("aria-label") || ""
                )
              );
            });
        if (search) {
          setNativeInputValue(search, name);
        }
      }
      row = await waitFor(function () {
        return findTableRowByName(name, options.nameCellIndex);
      }, 7000);
    }
    var edit = row && findClickableByText(["编辑", "Edit"], row, false);
    if (edit) {
      edit.click();
      return;
    }
    showRouteHint(
      row ? options.noEditMessage(name) : options.missingMessage(name)
    );
  }

  async function openCreateFromQuery(labels) {
    var query = new URLSearchParams(window.location.search);
    if (query.get("create") !== "1") {
      return;
    }
    var button = await waitFor(
      function () {
        return findClickableByText(labels, document, true);
      },
      7000
    );
    if (button) {
      button.click();
      return;
    }
    showRouteHint("已打开原生列表，但未能找到创建按钮。请刷新页面后重试。");
  }

  async function focusBackendFromQuery() {
    var query = new URLSearchParams(window.location.search);
    var name = query.get("name");
    if (!name) {
      return;
    }
    var search =
      document.querySelector("#keyword") ||
      Array.prototype.slice
        .call(document.querySelectorAll("input"))
        .find(function (input) {
          return /服务名称|service name/i.test(
            String(input.placeholder || input.getAttribute("aria-label") || "")
          );
        });
    if (search) {
      setNativeInputValue(search, name);
      var submit = findClickableByText(["查询", "Search"], document, true);
      if (submit) {
        submit.click();
      }
    }
    var row = await waitFor(
      function () {
        return findTableRowByName(name, 0) || null;
      },
      7000
    );
    if (row) {
      row.classList.add("mcp-topology-route-focus");
      row.setAttribute("tabindex", "-1");
      row.focus();
      return;
    }
    showRouteHint(
      "已打开服务列表，但未能定位“" + name + "”。请确认后端服务仍存在。"
    );
  }

  function initializeRouteIntegration() {
    if (isTopologyPage()) {
      return;
    }
    var path = window.location.pathname;
    if (path === "/mcp/detail") {
      openMCPDrawerFromQuery();
    } else if (path === "/mcp/list") {
      openCreateFromQuery(["创建MCP服务", "Create MCP Server"]);
    } else if (path === "/service-source") {
      openCreateFromQuery(["创建服务来源", "Create Service Source"]);
      openTableEditorFromQuery({
        searchPattern: null,
        nameCellIndex: 1,
        missingMessage: function (name) {
          return (
            "已打开服务来源列表，但未能找到“" +
            name +
            "”。该来源可能已删除，或当前列表未加载。"
          );
        },
        noEditMessage: function (name) {
          return (
            "已找到服务来源“" +
            name +
            "”，但原生来源列表没有“编辑”操作。内置来源、内部来源或当前权限范围不支持编辑。"
          );
        },
      });
    } else if (path === "/consumer") {
      openCreateFromQuery(["创建消费者", "Create Consumer"]);
      openTableEditorFromQuery({
        searchPattern: /消费者名称|consumer/i,
        nameCellIndex: 0,
        missingMessage: function (name) {
          return (
            "已打开消费者列表，但未能找到“" +
            name +
            "”。请确认消费者仍存在。"
          );
        },
        noEditMessage: function (name) {
          return (
            "已找到消费者“" +
            name +
            "”，但当前列表没有“编辑”操作。请确认当前账号有编辑权限。"
          );
        },
      });
    } else if (path === "/service") {
      focusBackendFromQuery();
    }
  }

  function start() {
    initializeTopologyPage();
    initializeRouteIntegration();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", start, { once: true });
  } else {
    start();
  }
})();
