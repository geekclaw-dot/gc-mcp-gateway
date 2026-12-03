-- json is the package's local MIT-licensed json.lua decoder.
local ns = "mcp.call.audit"
local function set(handle, key, value)
  handle:streamInfo():dynamicMetadata():set(ns, key, value)
end

-- Observe JSON messages without buffering an entire response in the proxy.
-- Oversize, non-JSON, and streaming MCP results remain unclassified.
local function message(handle)
  local kind = handle:headers():get("content-type") or ""
  if not kind:lower():match("^application/json") then return end
  local parts, size = {}, 0
  for chunk in handle:bodyChunks() do
    size = size + chunk:length()
    if size > 65536 then return end
    parts[#parts + 1] = chunk:getBytes(0, chunk:length())
  end
  local ok, value = pcall(json.decode, table.concat(parts))
  if ok and type(value) == "table" and value.jsonrpc == "2.0" then return value end
end

local function identifier(value)
  return type(value) == "string" and #value <= 128 and value:match("^[%w_.:/%-]+$")
end
function envoy_on_request(handle)
  local headers = handle:headers()
  local path = (headers:get(":path") or ""):match("^[^?]*")
  if not (path == "/mcp" or path:match("^/mcp%-servers/") or path:match("^/[%w%-]+/aggregate/mcp$")) then return end
  -- These identities can only be set by the filters that run after this one.
  headers:remove("x-mse-consumer")
  headers:remove("x-mvp-user")
  local service = path:match("^/mcp%-servers/([%w._%-]+)")
  -- A suffix or query may carry client data; only record the resource name.
  set(handle, "path", path:match("^/mcp%-servers/") and ("/mcp-servers/" .. (service or ""):sub(1, 128)) or path)
  local body = message(handle)
  if not body then return end
  if identifier(body.method) then set(handle, "method", body.method) end
  if body.method == "tools/call" and type(body.params) == "table" and identifier(body.params.name) then
    set(handle, "tool", body.params.name)
  end
end
function envoy_on_response(handle)
  if not handle:streamInfo():dynamicMetadata():get(ns) then return end
  local status = tonumber(handle:headers():get(":status"))
  if status == 401 or status == 403 then set(handle, "outcome", "denied"); return end
  if status and status >= 400 then set(handle, "outcome", "error"); return end
  local body = message(handle)
  if not body then return end
  if body.error ~= nil or (type(body.result) == "table" and body.result.isError == true) then
    set(handle, "outcome", "error")
  elseif type(body.result) == "table" and (body.result.isError == nil or body.result.isError == false) then
    set(handle, "outcome", "success")
  end
end
