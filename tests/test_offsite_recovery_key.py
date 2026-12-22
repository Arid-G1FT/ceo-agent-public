from hashlib import sha256
import io
from zipfile import ZipFile

import pytest

from scripts import offsite_recovery_key


def test_operator_saves_only_the_recipient_in_the_project(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    offline = tmp_path / "external"
    offline.mkdir()
    target = offline / "identity.txt"
    recipient = "age1" + "q" * 58
    calls = []

    def synthetic_generation(path):
        calls.append(path)
        path.write_text("synthetic private fixture")
        return recipient

    published = offsite_recovery_key.prepare(project, target, synthetic_generation)
    assert published.read_text().strip() == recipient
    assert list(published.parent.iterdir()) == [published]
    with pytest.raises(FileExistsError):
        offsite_recovery_key.prepare(project, offline / "second.txt", synthetic_generation)
    assert calls == [target]


def test_refuse_project_or_existing_private_destination(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    existing = tmp_path / "external-test-file"
    existing.write_text("untouched")
    for path in (project / "key.txt", existing):
        with pytest.raises((ValueError, FileExistsError)):
            offsite_recovery_key.prepare(project, path, lambda _: pytest.fail("generation must not run"))
    assert existing.read_text() == "untouched"


def test_tool_output_can_only_publish_a_public_recipient():
    public = "age1" + "q" * 58
    assert offsite_recovery_key.public_recipient("Public key: " + public + "\n") == public
    with pytest.raises(ValueError):
        offsite_recovery_key.public_recipient("synthetic unrelated output")


def test_clean_checkout_verifies_the_official_download_before_using_it(tmp_path, monkeypatch):
    cached = tmp_path / "absent.zip"
    sample = io.BytesIO()
    with ZipFile(sample, "w") as bundle:
        bundle.writestr("age/age-keygen.exe", b"test program")
    payload = sample.getvalue()
    monkeypatch.setattr(offsite_recovery_key, "ARCHIVE", cached)
    monkeypatch.setattr(offsite_recovery_key, "urlopen", lambda url, timeout: io.BytesIO(payload))
    monkeypatch.setattr(offsite_recovery_key, "DIGEST", sha256(payload).hexdigest())
    assert offsite_recovery_key.keygen_binary() == b"test program"
    cached.write_bytes(b"corrupt cache")
    with pytest.raises(ValueError):
        offsite_recovery_key.keygen_binary()


@pytest.mark.parametrize("answer", [None, "AGE-SECRET-KEY-1" + "P" * 58])
def test_note_cancel_or_failed_readback_never_registers(tmp_path, answer):
    private, public = "AGE-SECRET-KEY-1" + "Q" * 58, "age1" + "q" * 58
    generate = lambda: (private, public)
    if answer is None:
        assert offsite_recovery_key.prepare_note(tmp_path, lambda key: answer, generate) is None
    else:
        with pytest.raises(ValueError, match="不一致"):
            offsite_recovery_key.prepare_note(tmp_path, lambda key: answer, generate)
    assert not list(tmp_path.rglob("*"))


def test_note_confirmation_only_publishes_public_value_and_refuses_replacement(tmp_path):
    private, public = "AGE-SECRET-KEY-1" + "Q" * 58, "age1" + "q" * 58
    seen = []
    def confirm(key):
        seen.append(key)
        return "\n" + key + "\n"
    saved = offsite_recovery_key.prepare_note(tmp_path, confirm, lambda: (private, public))
    assert seen == [private] and saved.read_text().strip() == public
    assert [p for p in tmp_path.rglob("*") if p.is_file()] == [saved]
    with pytest.raises(FileExistsError):
        offsite_recovery_key.prepare_note(tmp_path, confirm, lambda: pytest.fail("must not replace key"))


def test_note_generation_keeps_identity_in_memory(tmp_path, monkeypatch):
    from types import SimpleNamespace
    private, public = "AGE-SECRET-KEY-1" + "Q" * 58, "age1" + "q" * 58
    monkeypatch.setattr(offsite_recovery_key, "ARCHIVE", tmp_path / "cache/bundle.zip")
    monkeypatch.setattr(offsite_recovery_key, "keygen_binary", lambda: b"synthetic program")
    def run(command, **options):
        assert len(command) == 1 and options["stdout"] == offsite_recovery_key.subprocess.PIPE
        assert "input" not in options and options["stdin"] == offsite_recovery_key.subprocess.DEVNULL
        return SimpleNamespace(returncode=0, stdout="# created for test\n" + private + "\n",
                               stderr="Public key: " + public + "\n")
    monkeypatch.setattr(offsite_recovery_key.subprocess, "run", run)
    assert offsite_recovery_key.generate() == (private, public)
    assert not [p for p in tmp_path.rglob("*") if p.is_file()]
