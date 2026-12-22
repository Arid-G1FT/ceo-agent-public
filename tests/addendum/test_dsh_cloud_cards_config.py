import sys

import pytest

from scripts import verify_dsh_cloud_cards as probe


def test_missing_dsh_root_fails_before_state_creation(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("CEO_AGENT_DSH_ROOT", raising=False)
    monkeypatch.setattr(probe, "ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", ["verify_dsh_cloud_cards.py"])
    with pytest.raises(SystemExit) as error:
        probe.main()
    assert error.value.code == 2
    assert "--dsh-root" in capsys.readouterr().err
    assert not (tmp_path / ".tools").exists()


def test_dsh_root_requires_explicit_valid_installation(tmp_path):
    for configured in (None, "relative/path", str(tmp_path / "missing"), str(tmp_path)):
        with pytest.raises(ValueError):
            probe.configured_dsh_root(configured)
    (tmp_path / "DeepSeek Harness.exe").touch()
    (tmp_path / "resources").mkdir()
    with pytest.raises(ValueError):
        probe.configured_dsh_root(str(tmp_path))
    (tmp_path / "resources" / "app.asar").touch()
    assert probe.configured_dsh_root(str(tmp_path)) == tmp_path.resolve()
