"""Build a static resource overlay for the pinned Higress Console at startup."""
from pathlib import Path
from zipfile import ZipFile
import base64
import json
import os
import hashlib
import re


BASE = "BOOT-INF/classes/static/"
DEST = Path("/tmp/mcp-console-ui/static")
BRAND = "企小勤 MCP 安全网关"
MARK = f'<svg xmlns="http://www.w3.org/2000/svg" width="250" height="34" viewBox="0 0 250 34"><text x="1" y="26" font-family="sans-serif" font-size="25" font-weight="700" fill="#194779">{BRAND}</text></svg>'
ICON = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><rect width="32" height="32" rx="6" fill="#194779"/><path d="M6 23V9l10 10L26 9v14" fill="none" stroke="white" stroke-width="3"/></svg>'


def svg_uri(svg):
    return "data:image/svg+xml;base64," + base64.b64encode(svg.encode()).decode()


def write(name, content):
    path = DEST / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def build():
    logo = json.dumps(svg_uri(MARK))
    alt = json.dumps(BRAND)
    # Only these three compiled views belong to the pinned Console version.
    replacements = {
        "p_layout-fb57bc236c0e41d4a1aa.js": [
            ('src:c,alt:"logo"', 'src:' + logo + ',alt:' + alt),
            # Keep the MCP group and its detail routes while flattening the AI menu.
            ("return e.filter(n).map((function e(t){return Object.assign({},t,{name:s(t.name",
             'return e.flatMap(item=>item.name==="menu.aiServiceManagement"'
             '?[{name:"配置拓扑",path:"/mcp-topology.html"},...(item.children||[]).filter(child=>child.path==="/mcp/list"),{name:"审计记录",path:"/mcp-audit.html"}]:[item])'
             '.filter(n).map((function e(t){return Object.assign({},t,{name:s(t.name'),
            ('menuItemRender:function(e,t){return e.path?',
             'menuItemRender:function(e,t){return ["/mcp-topology.html","/mcp-audit.html"].includes(e.path)?(0,o.tZ)("a",{href:e.path,children:t}):e.path?'),
            ("(0,o.tZ)(F,{}),", ""),  # upstream website navigation
            (",(0,o.tZ)(y,{})", ""),  # external support chatbot
        ],
        "p_login-index-f7e768aa1378ec058afb.js": [('alt:"logo",src:i', 'alt:' + alt + ',src:' + logo)],
        "p_init-index-9d71d9dbe8f8f2eeaf37.js": [('alt:"logo",src:o', 'alt:' + alt + ',src:' + logo)],
    }
    # Use the forwarded gateway port only for a local management session.
    # Named domains keep their configured scheme and address.
    port = int(os.environ.get("MCP_CONSOLE_GATEWAY_PORT", "8080"))
    fallback = ('(["127.0.0.1","localhost","[::1]"].includes(location.hostname) && '
                'location.protocol==="http:" ? "http://"+location.hostname+":%d" : '
                '"http://<higress-gateway-ip>")' % port)
    pending_tabs = ('{key:"resource",label:x("mcp.detail.resource"),children:(0,o.tZ)(w.Z,{children:x("misc.tbd")})},'
                    '{key:"prompt",label:x("mcp.detail.prompt"),children:(0,o.tZ)(w.Z,{children:x("misc.tbd")})},')
    replacements["p_mcp-detail-67cf3eea3689d75eb110.js"] = [
        ('useState)("http://<higress-gateway-ip>")', 'useState)(' + fallback + ')'),
        ('case 3:z("http://<higress-gateway-ip>")', 'case 3:z(' + fallback + ')'),
        ('defaultActiveKey:"sse"', 'defaultActiveKey:"http"'),
        ('label:x("mcp.detail.httpEndpoint"),children:"".concat(L||"http://<higress-gateway-ip>","/mcp-servers/").concat(E)',
         'label:x("mcp.detail.httpEndpoint"),children:(0,o.BX)(s.Fragment,{children:[L+"/mcp-servers/"+E,'
         '!L.includes("<")&&(0,o.tZ)(C.Z,{type:"link",onClick:function(){return Me(L+"/mcp-servers/"+E)},children:x("mcp.detail.copy")})]})'),
        ('"http://<higress-gateway-ip>"!==L&&', '"http://<higress-gateway-ip>"!==L&&!/^http:\\/\\/(127\\.0\\.0\\.1|localhost|\\[::1\\]):/.test(L)&&'),
        (pending_tabs, ""),
    ]
    replacements["p_login-index-f7e768aa1378ec058afb.js"].append((
        '(0,o.tZ)("a",{style:{float:"right"},children:e("login.forgotPassword")})',
        '(0,o.BX)("details",{style:{float:"right",maxWidth:"65%"},children:['
        '(0,o.tZ)("summary",{style:{cursor:"pointer"},children:e("login.forgotPassword")}),'
        'e("login.forgotPassword").includes("密码")?"请联系负责本次部署的管理员恢复管理台访问。":'
        '"Contact the deployment administrator to recover console access."]})',
    ))
    # A newly created server with selected consumers must enforce Key Auth.
    # Leave an existing server's explicitly configured switch untouched.
    replacements["458-46655d0edc9001d4da8c.js"] = [
        ('if("create"===t)A.resetFields();else',
         'if("create"===t){A.resetFields();A.setFieldValue("consumerAuth",true)}else'),
    ]
    avatar = "https://gw.alipayobjects.com/zos/antfincdn/XAosXuNZyF/BiazfanxmamNRoxxVxka.png"
    replacements["7017-66e51d538e48f60039fb.js"] = [(avatar, svg_uri(ICON))]
    background = "https://gw.alipayobjects.com/zos/rmsportal/TVYTbAXWheQpRcWDaDMu.svg"
    styles = ("p_login-index-2680dcef6be9aaefbcdb.css", "p_init-index-573d3d2b2d999a588508.css")
    with ZipFile("/app/higress-console.jar") as jar:
        for filename, edits in replacements.items():
            name = "js/" + filename
            js = jar.read(BASE + name).decode()
            for original, changed in edits:
                if js.count(original) != 1:
                    raise ValueError("Unexpected Console frontend in " + name)
                js = js.replace(original, changed)
            write(name, js)
        for filename in styles:
            name = "css/" + filename
            css = jar.read(BASE + name).decode()
            image = "url(" + background + ")"
            if css.count(image) != 1:
                raise ValueError("Unexpected Console background in " + name)
            # The upstream login form reserves a square slot for its icon.
            css = css.replace(".ant-pro-form-login-logo{height:70px;width:70px}",
                              ".ant-pro-form-login-logo{height:34px;width:250px;max-width:90vw}")
            write(name, css.replace(image, "none"))
        # Login and setup share most scripts. Keep their original evaluation
        # order but fetch them in one request over a high-latency tunnel.
        script_tag = re.compile(r'<script src="(/js/[^"]+)"></script>')
        def combine(match):
            parts = []
            for path in script_tag.findall(match.group()):
                path = path.split("?", 1)[0].lstrip("/")
                if path[3:] in replacements:
                    parts.append((DEST / path).read_bytes())
                else:
                    parts.append(jar.read(BASE + path))
            bundle = b"\n;\n".join(parts)
            name = "js/entry-" + hashlib.sha256(bundle).hexdigest()[:16] + ".js"
            write(name, bundle.decode("utf-8"))
            return '<script defer src="/' + name + '"></script>'
        for entry in jar.namelist():
            if entry.startswith(BASE) and entry.endswith(".html"):
                html = jar.read(entry).decode().replace("Higress Console", BRAND)
                html = html.replace('href="/higress.jpg" type="image/x-icon"', 'href="' + svg_uri(ICON) + '" type="image/svg+xml"')
                for filename in (*replacements, *styles):
                    html = html.replace(filename + '"', filename + '?brand=5"')
                page = entry[len(BASE):]
                if page in ("index.html", "init.html", "login.html"):
                    # Spring also serves index.html for extensionless SPA routes.
                    # Let the status render while the upstream stylesheets arrive.
                    html = html.replace('rel="stylesheet" type="text/css"', 'rel="stylesheet" type="text/css" media="print" onload="this.media=&quot;all&quot;"')
                    html = re.sub(r'(?:<script src="/js/[^"]+"></script>)+', combine, html)
                    html = html.replace('<div id="ice-container"></div>',
                        '<div id="ice-container"><p role="status" style="margin:12vh 8vw;font:18px sans-serif;color:#194779">'
                        + BRAND + ' · 正在加载管理台…</p></div>')
                write(page, html.replace("</body>", '<script defer src="/js/mcp-topology.js"></script></body>'))

    source = Path(__file__).parent
    for original, target in [("audit.html", "mcp-audit.html"), ("audit-ui.js", "js/mcp-audit.js"),
                             ("admin.css", "css/mcp-admin.css"), ("topology.html", "mcp-topology.html"),
                             ("topology.js", "js/mcp-topology.js"), ("topology.css", "css/mcp-topology.css")]:
        write(target, (source / original).read_text(encoding="utf-8"))
    install_audit_services()


def install_audit_services():
    audit_dir = Path("/data/mcp-audit")
    audit_dir.mkdir(mode=0o700, exist_ok=True)
    nginx = Path("/etc/nginx/plugin-server/nginx.conf")
    config = nginx.read_text()
    include = "include /data/gateway/console/console-nginx.conf;"
    if include not in config:
        if config.count("http {") != 1:
            raise ValueError("Unexpected bundled nginx configuration")
        nginx.write_text(config.replace("http {", "http {\n    " + include))
    supervisor = Path("/etc/supervisor/conf.d/supervisord.conf")
    config = supervisor.read_text()
    for name, script in [("mcp-audit", "audit_server.py"), ("mcp-management-relay", "management_relay.py")]:
        section = "[program:" + name + "]"
        if section not in config:
            config += ("\n" + section + "\ncommand=python3 -B /data/gateway/console/" + script +
                       "\nautostart=true\nautorestart=true\npriority=1\nredirect_stderr=true\n"
                       "stdout_logfile=/var/log/higress/" + name + ".log\nstdout_logfile_maxbytes=1MB\n")
    supervisor.write_text(config)


if __name__ == "__main__":
    build()
