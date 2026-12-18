"""Assemble the bundled pages at startup without a build step."""
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent / "web"


def render(name):
    def read(ext):
        return (WEB / f"{name}.{ext}").read_text(encoding="utf-8")

    script = read("js")
    if name != "assets":
        script = (WEB / "polling.js").read_text(encoding="utf-8") + "\n" + script
    nav = (WEB / "nav.html").read_text(encoding="utf-8")
    active = "/" if name == "dashboard" else "/" + name
    nav = nav.replace(f'class="nav-btn" href="{active}"',
                      f'class="nav-btn is-active" aria-current="page" href="{active}"')
    css = read("css") + (WEB / "search.css").read_text(encoding="utf-8")
    if name in ("dashboard", "resources", "agents"):
        css = (WEB / "rail.css").read_text(encoding="utf-8") + css
    script = (WEB / "search.js").read_text(encoding="utf-8") + "\n" + script
    return read("html").replace("{{nav}}", nav).replace("{{css}}", css).replace("{{js}}", script)


PROJECTS_PAGE = render("projects")
MODELS_PAGE = render("models")
TOOLS_PAGE = render("tools")
ASSETS_PAGE = render("assets")
AGENTS_PAGE = render("agents")
RESOURCES_PAGE = render("resources")
DASHBOARD_PAGE = render("dashboard")
