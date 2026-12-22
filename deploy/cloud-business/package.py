"""Build a fresh upload directory containing the business server and its source dependencies."""
import argparse
from html.parser import HTMLParser
from pathlib import Path
import re
import shutil


RELEASE = Path(__file__).resolve().parent
ROOT = RELEASE.parents[1]
SOURCE_FILES = {
    "packages/contracts": ("deerflow", "deerflow_channel", "deerflow_context", "deerflow_inference", "deerflow_report", "enums", "schemas", "secrets", "v2"),
    "services/control_plane": (
        "collaboration", "coordinator_gateway", "deerflow_container_lifecycle", "deerflow_lifecycle", "domain", "exchange", "foundation", "governance", "host", "host_common", "routing",
        "kickoff_report", "learning", "main", "memory", "meter", "organization", "postgres_store", "routines", "store", "system_ops", "v2_migration",
    ),
    "services/control_plane/planning": ("__init__", "continuation", "contracts", "delegation", "delivery", "design", "drafts", "engineering", "explore", "feedback", "iteration", "panel", "project_channel", "staffing", "staffing_evidence"),
    "services/coordinator": ("api", "core", "relay", "schemas", "web_provider"),
    "adapters/executors/fake": ("provider",),
    "adapters/executors/kimi_code": ("__init__", "provider"),
    "adapters/notifications": ("ntfy",),
}


class EntryAssets(HTMLParser):
    def __init__(self):
        super().__init__()
        self.js = []
        self.css = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "script" and "src" in attributes:
            self.js.append(attributes["src"])
        if tag == "link" and "stylesheet" in (attributes.get("rel") or "").lower().split():
            self.css.append(attributes.get("href"))


def stage_frontend(frontend_dir, destination):
    dist = frontend_dir.resolve(strict=True)
    if dist != ROOT.resolve() / "apps/web/dist":
        raise ValueError("expected the application build in apps/web/dist")
    index = dist / "index.html"
    if index.is_symlink():
        raise ValueError("unexpected index.html link")
    parser = EntryAssets()
    parser.feed(index.read_text(encoding="utf-8"))
    names = ["index.html", "manifest.webmanifest", "icon.svg", "sw.js"]
    for extension, refs in (("js", parser.js), ("css", parser.css)):
        if len(refs) != 1 or not refs[0] or not re.fullmatch(rf"/?assets/index-[A-Za-z0-9_-]+\.{extension}", refs[0]):
            raise ValueError("expected one local hashed asset of each type")
        names.append(refs[0].removeprefix("/"))
    web = destination / "web"
    (web / "assets").mkdir(parents=True)
    for name in names:
        source = dist / name
        if source.resolve(strict=True) != source:
            raise ValueError("unexpected static asset link")
        shutil.copyfile(source, web / name)
    mobile = ROOT / "services/control_plane/mobile.py"
    if mobile.resolve(strict=True) != mobile:
        raise ValueError("unexpected mobile module link")
    shutil.copyfile(mobile, destination / "services/control_plane/mobile.py")
    for name in ("mobile_network_preflight.py", "private_mobile.py"):
        shutil.copyfile(RELEASE / name, destination / name)


def stage(destination: Path, frontend_dir=None):
    destination.mkdir(parents=True, exist_ok=False)
    for relative, modules in SOURCE_FILES.items():
        directory = ROOT / relative
        target = destination / relative
        target.mkdir(parents=True)
        for module in modules:
            source = directory / (module + ".py")
            if source.resolve().parent != directory.resolve():
                raise ValueError("source outside the release directory")
            shutil.copyfile(source, target / source.name)
    for name in ("Dockerfile", "business_server.py", "cloud_window.py", "verify_business.py", "volume_server.py",
                 "offsite_daily.py", "offsite_object.py", "pg_recovery.py", "railway.toml", "requirements.txt",
                 "deerflow_operator.py", "deerflow_channel.py", "deerflow_stdio.py"):
        shutil.copyfile(RELEASE / name, destination / name)
    if frontend_dir is not None:
        stage_frontend(frontend_dir, destination)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--frontend-dir", type=Path, help="include only this project's built apps/web/dist")
    args = parser.parse_args()
    stage(args.destination, args.frontend_dir)
    print(args.destination.resolve())
