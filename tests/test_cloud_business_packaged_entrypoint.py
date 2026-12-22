import importlib.util
from pathlib import Path
import shutil
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
RELEASE = ROOT / "deploy/cloud-business"


def test_packaged_mobile_application_imports_from_the_release_alone(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("package", RELEASE / "package.py")
    pack = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pack)
    checkout = tmp_path / "checkout"
    pack.stage(checkout)
    shutil.copyfile(ROOT / "services/control_plane/mobile.py", checkout / "services/control_plane/mobile.py")
    dist = checkout / "apps/web/dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text('<script src="/assets/index-A.js"></script>'
                                     '<link rel="stylesheet" href="/assets/index-B.css">')
    for name in ("icon.svg", "manifest.webmanifest", "sw.js", "assets/index-A.js", "assets/index-B.css"):
        (dist / name).write_text("fixture")
    monkeypatch.setattr(pack, "ROOT", checkout)
    release = tmp_path / "release"
    pack.stage(release, frontend_dir=dist)
    code = """
import sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd()))
from business_server import validation_app
app = validation_app()
assert any(getattr(r, "path", "") == "/mobile" for r in app.routes)
assert any(getattr(r, "path", "") == "/api/mobile/task" for r in app.routes)
import mobile_network_preflight
for name, module in sys.modules.copy().items():
    if name.startswith(("services.", "packages.", "adapters.")) and getattr(module, "__file__", None):
        assert Path(module.__file__).resolve().is_relative_to(Path.cwd()), name
"""
    subprocess.run([sys.executable, "-I", "-B", "-c", code], cwd=release, check=True)
