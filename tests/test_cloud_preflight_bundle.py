from pathlib import Path
import tomllib


def test_railway_database_probe_is_a_bounded_private_upload():
    root = Path(__file__).resolve().parents[1] / "deploy/cloud-validation"
    assert {p.name for p in root.iterdir()} == {"Dockerfile", "probe.sh", "railway.toml"}
    dockerfile = (root / "Dockerfile").read_text()
    assert "USER postgres" in dockerfile and "COPY probe.sh " in dockerfile
    assert "EXPOSE" not in dockerfile and "COPY ." not in dockerfile
    config = tomllib.loads((root / "railway.toml").read_text())
    assert config["deploy"]["restartPolicyType"] == "NEVER"
    script = (root / "probe.sh").read_text()
    assert "listen_addresses=127.0.0.1" in script
    assert "--auth-local=peer" in script and "--auth-host=scram-sha-256" in script
    assert "ON_ERROR_STOP=1" in script


def test_cloud_probe_requires_an_instance_id_and_keeps_the_first_writer():
    script = (Path(__file__).resolve().parents[1] / "deploy/cloud-validation/probe.sh").read_text()
    assert "RAILWAY_VOLUME_MOUNT_PATH" in script and "RAILWAY_DEPLOYMENT_ID" in script
    assert "CREATE TABLE IF NOT EXISTS" in script
    assert "ON CONFLICT DO NOTHING" in script
    assert "first_writer=" in script and "current_deployment=" in script
