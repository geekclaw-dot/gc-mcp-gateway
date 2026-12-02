"""Build a static resource overlay for the pinned Higress Console at startup."""
from pathlib import Path
from zipfile import ZipFile
import base64
import json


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
            ("(0,o.tZ)(F,{}),", ""),  # upstream website navigation
            (",(0,o.tZ)(y,{})", ""),  # external support chatbot
        ],
        "p_login-index-f7e768aa1378ec058afb.js": [('alt:"logo",src:i', 'alt:' + alt + ',src:' + logo)],
        "p_init-index-9d71d9dbe8f8f2eeaf37.js": [('alt:"logo",src:o', 'alt:' + alt + ',src:' + logo)],
    }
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
        for entry in jar.namelist():
            if entry.startswith(BASE) and entry.endswith(".html"):
                html = jar.read(entry).decode().replace("Higress Console", BRAND)
                html = html.replace('href="/higress.jpg" type="image/x-icon"', 'href="' + svg_uri(ICON) + '" type="image/svg+xml"')
                for filename in (*replacements, *styles):
                    html = html.replace(filename + '"', filename + '?brand=3"')
                write(entry[len(BASE):], html)


if __name__ == "__main__":
    build()
