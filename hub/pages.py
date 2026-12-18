"""Assemble the four bundled pages at startup without a build step."""
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent / "web"


def render(name):
    def read(ext):
        return (WEB / f"{name}.{ext}").read_text(encoding="utf-8")

    script = read("js")
    if name != "assets":
        script = (WEB / "polling.js").read_text(encoding="utf-8") + "\n" + script
    return read("html").replace("{{css}}", read("css")).replace("{{js}}", script)


PROJECTS_PAGE = render("projects")
MODELS_PAGE = render("models")
TOOLS_PAGE = render("tools")
ASSETS_PAGE = render("assets")
