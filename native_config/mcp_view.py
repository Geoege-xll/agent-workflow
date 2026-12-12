"""Serve the existing model editor as a self-contained MCP Apps resource."""

from pathlib import Path
import re

from .transport import service_version

WEB_ROOT = Path(__file__).resolve().parent / "web"
THEME = WEB_ROOT.parents[1] / "templates" / "prototype" / "tool-theme.css"


def render_model_settings() -> str:
    page = (WEB_ROOT / "index.html").read_text(encoding="utf-8")
    styles = (THEME, WEB_ROOT / "console.css")
    scripts = ("connection.js", "native-definitions.js", "mcp-connection.js", "console.js")
    # Only fixed, packaged assets enter the document. Put scripts after the markup
    # so the shared editor runs at the same point as its deferred browser scripts.
    for path in styles:
        stylesheet = path.read_text(encoding="utf-8")
        page = page.replace(f'<link rel="stylesheet" href="/{path.name}">', f"<style>\n{stylesheet}\n</style>")
    script_tags = []
    for name in scripts:
        source = (WEB_ROOT / name).read_text(encoding="utf-8")
        source = re.sub(r"</script", r"<\\/script", source, flags=re.IGNORECASE)
        script_tags.append(f"<script>\n{source}\n</script>")
        page = page.replace(f'<script src="/{name}" defer></script>', "")
    page = page.replace('<body class="sg-page sg-scope">',
                        f'<body class="sg-page sg-scope" data-transport="mcp" data-app-version="{service_version()}">')
    return page.replace("</body>", "\n".join(script_tags) + "\n</body>")
