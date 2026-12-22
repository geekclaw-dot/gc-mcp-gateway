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
            # Rebuild the sidebar into the operator groups and keep topology first.
            ("return e.filter(n).map((function e(t){return Object.assign({},t,{name:s(t.name",
             (
                 'return (()=>{'
                 'const menuIcon=d=>(0,o.tZ)("span",{role:"img","aria-hidden":!0,className:"anticon",children:(0,o.tZ)("svg",{viewBox:"64 64 896 896",focusable:"false",width:"1em",height:"1em",fill:"currentColor","aria-hidden":"true",children:(0,o.tZ)("path",{d:d})})});'
                 'const byPath={};const walk=items=>(items||[]).forEach(item=>{if(item.path)byPath[item.path]=item;walk(item.children)});walk(e.filter(n));'
                 'const leaf=(path,name,icon)=>{const item=byPath[path];return item?Object.assign({},item,{name:name,icon:icon||item.icon,children:null,hideChildrenInMenu:!0}):null};'
                 'const customLeaf=(path,name,icon)=>({name:name,path:path,icon:icon,children:null,hideChildrenInMenu:!0});'
                 'const group=(name,icon,children)=>({name:name,icon:icon,children:children.filter(Boolean)});'
                 'const ai=e.find(item=>item.name==="menu.aiServiceManagement")||{};'
                 'return ['
                 '{name:"配置拓扑",path:"/topology",icon:menuIcon("M908 640H804V488c0-4.4-3.6-8-8-8H548v-96h108c8.8 0 16-7.2 16-16V80c0-8.8-7.2-16-16-16H368c-8.8 0-16 7.2-16 16v288c0 8.8 7.2 16 16 16h108v96H228c-4.4 0-8 3.6-8 8v152H116c-8.8 0-16 7.2-16 16v288c0 8.8 7.2 16 16 16h288c8.8 0 16-7.2 16-16V656c0-8.8-7.2-16-16-16H292v-88h440v88H620c-8.8 0-16 7.2-16 16v288c0 8.8 7.2 16 16 16h288c8.8 0 16-7.2 16-16V656c0-8.8-7.2-16-16-16zm-564 76v168H176V716h168zm84-408V140h168v168H428zm420 576H680V716h168v168z")},'
                 'group("服务配置",(byPath["/service"]||{}).icon,[leaf("/service-source","来源配置"),leaf("/service","服务列表"),leaf("/mcp/list","MCP配置",ai.icon)]),'
                 'group("转发配置",(byPath["/route"]||{}).icon,[leaf("/route","路由配置"),leaf("/plugin","插件管理")]),'
                 'group("用户角色",menuIcon("M858.5 763.6c-18.9-44.8-46.1-85-80.6-119.5-34.5-34.5-74.7-61.6-119.5-80.6-0.4-0.2-0.8-0.3-1.2-0.5C719.5 518 760 444.7 760 362c0-137-111-248-248-248S264 225 264 362c0 82.7 40.5 156 102.8 201.1-0.4 0.2-0.8 0.3-1.2 0.5-44.8 18.9-85 46-119.5 80.6-34.5 34.5-61.6 74.7-80.6 119.5C146.9 807.5 137 854 136 901.8c-0.1 4.5 3.5 8.2 8 8.2h60c4.4 0 7.9-3.5 8-7.8 2-77.2 33-149.5 87.8-204.3 56.7-56.7 132-87.9 212.2-87.9s155.5 31.2 212.2 87.9C779 752.7 810 825 812 902.2c0.1 4.4 3.6 7.8 8 7.8h60c4.5 0 8.1-3.7 8-8.2-1-47.8-10.9-94.3-29.5-138.2zM512 534c-45.9 0-89.1-17.9-121.6-50.4S340 407.9 340 362c0-45.9 17.9-89.1 50.4-121.6S466.1 190 512 190s89.1 17.9 121.6 50.4S684 316.1 684 362c0 45.9-17.9 89.1-50.4 121.6S557.9 534 512 534z"),[customLeaf("/users","用户管理",menuIcon("M858.5 763.6c-18.9-44.8-46.1-85-80.6-119.5-34.5-34.5-74.7-61.6-119.5-80.6-0.4-0.2-0.8-0.3-1.2-0.5C719.5 518 760 444.7 760 362c0-137-111-248-248-248S264 225 264 362c0 82.7 40.5 156 102.8 201.1-0.4 0.2-0.8 0.3-1.2 0.5-44.8 18.9-85 46-119.5 80.6-34.5 34.5-61.6 74.7-80.6 119.5C146.9 807.5 137 854 136 901.8c-0.1 4.5 3.5 8.2 8 8.2h60c4.4 0 7.9-3.5 8-7.8 2-77.2 33-149.5 87.8-204.3 56.7-56.7 132-87.9 212.2-87.9s155.5 31.2 212.2 87.9C779 752.7 810 825 812 902.2c0.1 4.4 3.6 7.8 8 7.8h60c4.5 0 8.1-3.7 8-8.2-1-47.8-10.9-94.3-29.5-138.2zM512 534c-45.9 0-89.1-17.9-121.6-50.4S340 407.9 340 362c0-45.9 17.9-89.1 50.4-121.6S466.1 190 512 190s89.1 17.9 121.6 50.4S684 316.1 684 362c0 45.9-17.9 89.1-50.4 121.6S557.9 534 512 534z")),customLeaf("/roles","角色管理",menuIcon("M858.5 763.6c-18.9-44.8-46.1-85-80.6-119.5-34.5-34.5-74.7-61.6-119.5-80.6-0.4-0.2-0.8-0.3-1.2-0.5C719.5 518 760 444.7 760 362c0-137-111-248-248-248S264 225 264 362c0 82.7 40.5 156 102.8 201.1-0.4 0.2-0.8 0.3-1.2 0.5-44.8 18.9-85 46-119.5 80.6-34.5 34.5-61.6 74.7-80.6 119.5C146.9 807.5 137 854 136 901.8c-0.1 4.5 3.5 8.2 8 8.2h60c4.4 0 7.9-3.5 8-7.8 2-77.2 33-149.5 87.8-204.3 56.7-56.7 132-87.9 212.2-87.9s155.5 31.2 212.2 87.9C779 752.7 810 825 812 902.2c0.1 4.4 3.6 7.8 8 7.8h60c4.5 0 8.1-3.7 8-8.2-1-47.8-10.9-94.3-29.5-138.2zM512 534c-45.9 0-89.1-17.9-121.6-50.4S340 407.9 340 362c0-45.9 17.9-89.1 50.4-121.6S466.1 190 512 190s89.1 17.9 121.6 50.4S684 316.1 684 362c0 45.9-17.9 89.1-50.4 121.6S557.9 534 512 534z"))]),'
                 'group("系统配置",(byPath["/system"]||{}).icon,[leaf("/domain","域名管理"),leaf("/tls-certificate","证书管理"),{name:"审计记录",path:"/audit",icon:menuIcon("M296 250c-4.4 0-8 3.6-8 8v48c0 4.4 3.6 8 8 8h384c4.4 0 8-3.6 8-8v-48c0-4.4-3.6-8-8-8H296zm184 144H296c-4.4 0-8 3.6-8 8v48c0 4.4 3.6 8 8 8h184c4.4 0 8-3.6 8-8v-48c0-4.4-3.6-8-8-8zm-48 458H208V148h560v320c0 4.4 3.6 8 8 8h56c4.4 0 8-3.6 8-8V108c0-17.7-14.3-32-32-32H168c-17.7 0-32 14.3-32 32v784c0 17.7 14.3 32 32 32h264c4.4 0 8-3.6 8-8v-56c0-4.4-3.6-8-8-8zm440-88H728v-36.6c46.3-13.8 80-56.6 80-107.4 0-61.9-50.1-112-112-112s-112 50.1-112 112c0 50.7 33.7 93.6 80 107.4V764H520c-8.8 0-16 7.2-16 16v152c0 8.8 7.2 16 16 16h352c8.8 0 16-7.2 16-16V780c0-8.8-7.2-16-16-16zM646 620c0-27.6 22.4-50 50-50s50 22.4 50 50-22.4 50-50 50-50-22.4-50-50zm180 266H566v-60h260v60z")}])'
                 '].filter(Boolean);'
                 '})().filter(n).map((function e(t){return Object.assign({},t,{name:s(t.name'
             )),
            ("(0,o.tZ)(F,{}),", ""),  # upstream website navigation
            (",(0,o.tZ)(y,{})", ""),  # external support chatbot
            ("footerRender:function(){return(0,o.tZ)(Q,{})}", "footerRender:function(){return null}"),
        ],
        "p_index-1782fde98b54e1bd0d4b.js": [(
            'function f(){var e=(0,r.Z)(o.Z.useModel("config"),1)[0],n=(0,a.s0)();(0,i.useEffect)((function(){var t=(e?e.properties:{})[s.sX]||"/route";n(t,{replace:!0})}),[])}',
            'function f(){var e=(0,r.Z)(o.Z.useModel("config"),1)[0],n=(0,a.s0)();(0,i.useEffect)((function(){n((e?e.properties:{})[s.sX]||"/topology",{replace:!0})}),[])}',
        )],
        "main-3983e481acf2f605faa8.js": [(
            '{path:"service",load:',
            '{path:"topology",load:function(){return Promise.all([a.e(9774),a.e(3662),a.e(8695),a.e(3971),a.e(5091),a.e(2209),a.e(895),a.e(1296),a.e(4834),a.e(1084),a.e(8813),a.e(656),a.e(821),a.e(7867),a.e(7599),a.e(3573),a.e(7144),a.e(4673),a.e(3765),a.e(3108),a.e(7479),a.e(9930),a.e(9566),a.e(9224),a.e(8275)]).then(a.bind(a,78879))},componentName:"service-index",index:!0,id:"topology/index",exact:!0,exports:["default"]},{path:"audit",load:function(){return Promise.all([a.e(9774),a.e(3662),a.e(8695),a.e(3971),a.e(5091),a.e(2209),a.e(895),a.e(1296),a.e(4834),a.e(1084),a.e(8813),a.e(656),a.e(821),a.e(7867),a.e(7599),a.e(3573),a.e(7144),a.e(4673),a.e(3765),a.e(3108),a.e(7479),a.e(9930),a.e(9566),a.e(9224),a.e(8275)]).then(a.bind(a,78879))},componentName:"service-index",index:!0,id:"audit/index",exact:!0,exports:["default"]},{path:"roles",load:function(){return Promise.all([a.e(9774),a.e(3662),a.e(8695),a.e(3971),a.e(5091),a.e(2209),a.e(895),a.e(1296),a.e(4834),a.e(1084),a.e(8813),a.e(656),a.e(821),a.e(7867),a.e(7599),a.e(3573),a.e(7144),a.e(4673),a.e(3765),a.e(3108),a.e(7479),a.e(9930),a.e(9566),a.e(9224),a.e(8275)]).then(a.bind(a,78879))},componentName:"service-index",index:!0,id:"roles/index",exact:!0,exports:["default"]},{path:"users",load:function(){return Promise.all([a.e(9774),a.e(3662),a.e(8695),a.e(3971),a.e(5091),a.e(2209),a.e(895),a.e(1296),a.e(4834),a.e(1084),a.e(8813),a.e(656),a.e(821),a.e(7867),a.e(7599),a.e(3573),a.e(7144),a.e(4673),a.e(3765),a.e(3108),a.e(7479),a.e(9930),a.e(9566),a.e(9224),a.e(8275)]).then(a.bind(a,78879))},componentName:"service-index",index:!0,id:"users/index",exact:!0,exports:["default"]},{path:"service",load:',
        )],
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
    # Gateway callee authorization uses roles, not Key Auth consumers.
    replacements["458-46655d0edc9001d4da8c.js"] = [
        ('if("create"===t)A.resetFields();else',
         'if("create"===t){A.resetFields();A.setFieldValue("consumerAuth",false)}else'),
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
                    html = html.replace(filename + '"', filename + '?brand=6"')
                page = entry[len(BASE):]
                if page in ("index.html", "init.html", "login.html"):
                    # Spring also serves index.html for extensionless SPA routes.
                    # Let the status render while the upstream stylesheets arrive.
                    html = html.replace('rel="stylesheet" type="text/css"', 'rel="stylesheet" type="text/css" media="print" onload="this.media=&quot;all&quot;"')
                    html = re.sub(r'(?:<script src="/js/[^"]+"></script>)+', combine, html)
                    html = html.replace('<div id="ice-container"></div>',
                        '<div id="ice-container"><p role="status" style="margin:12vh 8vw;font:18px sans-serif;color:#194779">'
                        + BRAND + ' · 正在加载管理台…</p></div>')
                write(page, html.replace("</body>", '<script defer src="/js/mcp-topology.js?v=limit-input"></script><script defer src="/js/mcp-audit.js?v=audit-type"></script><script defer src="/js/mcp-governance.js?v=limit-input"></script><script defer src="/js/mcp-console-pages.js?v=audit-filter"></script></body>'))

    source = Path(__file__).parent
    for original, target in [("audit.html", "mcp-audit.html"), ("audit-ui.js", "js/mcp-audit.js"),
                             ("admin.css", "css/mcp-admin.css"), ("topology.html", "mcp-topology.html"),
                             ("topology.js", "js/mcp-topology.js"), ("topology.css", "css/mcp-topology.css"),
                             ("console-pages.js", "js/mcp-console-pages.js"),
                             ("governance-ui.js", "js/mcp-governance.js")]:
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
    Path("/data/mcp-governance").mkdir(mode=0o700, exist_ok=True)
    for name, script in [("mcp-audit", "audit_server.py"), ("mcp-management-relay", "management_relay.py"),
                         ("mcp-callee-auth", "callee_auth.py")]:
        section = "[program:" + name + "]"
        if section not in config:
            config += ("\n" + section + "\ncommand=python3 -B /data/gateway/console/" + script +
                       "\nautostart=true\nautorestart=true\npriority=1\nredirect_stderr=true\n"
                       "stdout_logfile=/var/log/higress/" + name + ".log\nstdout_logfile_maxbytes=1MB\n")
    supervisor.write_text(config)


if __name__ == "__main__":
    build()
