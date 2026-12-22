import hashlib
import io
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile

import pytest

from scripts.master_railway_business import unpack_release


def test_operator_can_freeze_a_private_release_with_the_mobile_frontend(tmp_path):
    root = Path(__file__).resolve().parents[1]
    checkout = tmp_path / "checkout"
    subprocess.run([sys.executable, str(root / "deploy/cloud-business/package.py"), str(checkout)], check=True)
    for name in ("scripts/master_railway_business.py", "deploy/cloud-business/package.py"):
        destination = checkout / name
        destination.parent.mkdir(parents=True)
        shutil.copyfile(root / name, destination)
    for name in ("Dockerfile", "business_server.py", "cloud_window.py", "verify_business.py", "volume_server.py",
                 "offsite_daily.py", "offsite_object.py", "pg_recovery.py", "railway.toml", "requirements.txt",
                 "deerflow_operator.py", "deerflow_channel.py", "deerflow_stdio.py"):
        shutil.copyfile(checkout / name, checkout / "deploy/cloud-business" / name)
    for optional in ("mobile_network_preflight.py", "private_mobile.py"):
        shutil.copyfile(root / "deploy/cloud-business" / optional, checkout / "deploy/cloud-business" / optional)
    (checkout / "services/control_plane/mobile.py").write_text("# synthetic")
    web = checkout / "apps/web/dist"
    (web / "assets").mkdir(parents=True)
    (web / "index.html").write_text('<script src="/assets/index-ab.js"></script>'
                                    '<link rel="stylesheet" href="/assets/index-ab.css">')
    for name in ("icon.svg", "sw.js", "manifest.webmanifest", "assets/index-ab.js", "assets/index-ab.css"):
        (web / name).write_text("synthetic")
    directory = tmp_path / "upload"
    subprocess.run([sys.executable, "scripts/master_railway_business.py", str(directory),
                    "--frontend-dir", "apps/web/dist"], cwd=checkout, check=True)
    bundle, = directory.glob("ceo-business-*.zip")
    with zipfile.ZipFile(bundle) as package:
        assert package.read("web/index.html") == (web / "index.html").read_bytes()
        assert package.read("services/control_plane/mobile.py") == b"# synthetic"
    launcher = (directory / "railway-start.txt").read_text(encoding="utf-8")
    assert hashlib.sha256(bundle.read_bytes()).hexdigest() in launcher
    assert "def package(" not in launcher


def test_exact_release_required_before_extracting(tmp_path):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as release:
        release.writestr("volume_server.py", "print('synthetic')")
    data = stream.getvalue()
    with pytest.raises(ValueError, match="digest"):
        unpack_release(data, "0" * 64, tmp_path)
    assert list(tmp_path.iterdir()) == []
    unpack_release(data, hashlib.sha256(data).hexdigest(), tmp_path)
    assert (tmp_path / "volume_server.py").is_file()


def test_release_members_must_be_contained_application_files(tmp_path):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as release:
        release.writestr("volume_server.py", "run")
        release.writestr("../outside.py", "test")
    data = stream.getvalue()
    with pytest.raises(ValueError, match="member"):
        unpack_release(data, hashlib.sha256(data).hexdigest(), tmp_path)
    assert not list(tmp_path.iterdir())


def test_child_gets_only_validated_schedule_and_never_bucket_or_model_credentials():
    from scripts.master_railway_business import application_environment
    env = {"AWS_SECRET_ACCESS_KEY": "synthetic", "CEO_AGENT_NTFY_TOPIC": "synthetic",
           "DEEPSEEK_API_KEY": "synthetic", "RAILWAY_DEPLOYMENT_ID": "run"}
    clean = application_environment(env)
    assert clean["RAILWAY_DEPLOYMENT_ID"] == "run"
    assert not set(clean).intersection({"AWS_SECRET_ACCESS_KEY", "CEO_AGENT_NTFY_TOPIC", "DEEPSEEK_API_KEY",
                                       "CEO_AGENT_OFFLINE_WINDOW_UTC"})
    env["CEO_AGENT_OFFLINE_WINDOW_UTC"] = "2026-11-18T11:00:00Z"
    assert application_environment(env)["CEO_AGENT_OFFLINE_WINDOW_UTC"] == env["CEO_AGENT_OFFLINE_WINDOW_UTC"]
    env["CEO_AGENT_OFFLINE_WINDOW_UTC"] = "2026-02-30T23:00:00Z"
    with pytest.raises(ValueError):
        application_environment(env)


def test_release_accepts_only_the_built_pwa_assets(tmp_path):
    files = ["volume_server.py", "web/index.html", "web/icon.svg", "web/manifest.webmanifest", "web/sw.js",
             "web/assets/index-JWf9_aB2.js", "web/assets/index-a1B2c3D4.css"]
    for extra in ("web/private-config.json", None):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as release:
            for name in files + ([extra] if extra else []):
                release.writestr(name, "synthetic")
        data = buf.getvalue()
        digest = hashlib.sha256(data).hexdigest()
        if extra:
            with pytest.raises(ValueError):
                unpack_release(data, digest, tmp_path)
        else:
            unpack_release(data, digest, tmp_path)
            assert (tmp_path / "web/index.html").is_file()
