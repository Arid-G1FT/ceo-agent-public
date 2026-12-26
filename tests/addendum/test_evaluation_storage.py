import io
import os
from pathlib import Path
import runpy
import socket
import sqlite3
import subprocess
import sys
from types import SimpleNamespace

import pytest


ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def storage_sandbox(tmp_path):
    inherited = tmp_path.with_name(tmp_path.name + "-inherited")
    environment = {
        "CEO_AGENT_DB_BACKEND": "postgres",
        "CEO_AGENT_DB_EXISTING_ONLY": "1",
        "CEO_AGENT_OWNER_RETURN_RECEIPTS": "1",
        "CEO_AGENT_PLANNING": "1",
        "CEO_AGENT_LOCAL_DRAFTS": "1",
        "PGHOST": "synthetic.invalid",
        "PGSERVICE": "synthetic-service",
        "PGPASSFILE": str(inherited / "synthetic-pgpass"),
    }
    for key in ("CEO_AGENT_DB", "CEO_AGENT_ARTIFACTS", "CEO_AGENT_WORKSPACES",
                "CEO_AGENT_LEDGER", "CEO_AGENT_BACKUPS", "TEMP", "TMP", "TMPDIR"):
        environment[key] = str(inherited / key.lower())
    store_environments = []

    def forbidden(*args, **kwargs):
        pytest.fail("Storage isolation regression attempted external I/O")

    def fake_store():
        store_environments.append(os.environ.copy())
        return object()

    class FakeClient:
        def __init__(self, app, **kwargs):
            pass

        def __enter__(self):
            fake_store()
            return self

        def __exit__(self, *exc):
            fake_store()
            self.close()

        def close(self):
            pass

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(os, "environ", environment)
        patch.setattr(sys, "path", sys.path[:])
        patch.setattr(sqlite3, "connect", forbidden)
        patch.setattr(socket, "getaddrinfo", forbidden)
        patch.setattr(socket.socket, "connect", forbidden)
        patch.setattr(socket.socket, "connect_ex", forbidden)
        patch.setattr(subprocess, "Popen", forbidden)
        patch.setitem(sys.modules, "fastapi.testclient", SimpleNamespace(TestClient=FakeClient))
        patch.setitem(sys.modules, "services.control_plane.main", SimpleNamespace(create_app=object))
        patch.setitem(sys.modules, "services.control_plane.store", SimpleNamespace(Store=fake_store))
        patch.setitem(sys.modules, "services.control_plane.postgres_store",
                      SimpleNamespace(connect=forbidden, initialize=forbidden))
        yield SimpleNamespace(environment=environment, stores=store_environments, patch=patch)


def assert_isolated(environment, directory, *path_keys):
    assert environment["CEO_AGENT_DB_BACKEND"] == "sqlite"
    assert "CEO_AGENT_DB_EXISTING_ONLY" not in environment
    assert "CEO_AGENT_OWNER_RETURN_RECEIPTS" not in environment
    for key in path_keys:
        assert Path(environment[key]).resolve().is_relative_to(directory.resolve()), key


def test_deerflow_kernel_uses_temporary_sqlite_at_lifespan_start(storage_sandbox, tmp_path):
    script = runpy.run_path(str(ROOT / "scripts/master_deerflow_run.py"))
    directory = tmp_path / "deerflow"
    directory.mkdir()
    parent_environment = storage_sandbox.environment.copy()

    with pytest.raises(RuntimeError, match="synthetic body failure"):
        with script["kernel_api"](directory):
            raise RuntimeError("synthetic body failure")

    assert len(storage_sandbox.stores) == 2
    for environment in storage_sandbox.stores:
        assert_isolated(environment, directory, "CEO_AGENT_DB", "CEO_AGENT_ARTIFACTS",
                        "CEO_AGENT_BACKUPS", "CEO_AGENT_WORKSPACES")
    assert storage_sandbox.environment == parent_environment


def test_deerflow_nested_kernel_restores_outer_and_absent_paths(storage_sandbox, tmp_path):
    kernel_api = runpy.run_path(str(ROOT / "scripts/master_deerflow_run.py"))["kernel_api"]
    outer, inner = tmp_path / "outer", tmp_path / "inner"
    outer.mkdir()
    inner.mkdir()
    environment = storage_sandbox.environment
    del environment["CEO_AGENT_DB"], environment["CEO_AGENT_WORKSPACES"]
    parent = environment.copy()
    with kernel_api(outer):
        assert_isolated(environment, outer, "CEO_AGENT_DB", "CEO_AGENT_WORKSPACES")
        saved = environment.copy()
        with kernel_api(inner):
            assert_isolated(environment, inner, "CEO_AGENT_DB", "CEO_AGENT_WORKSPACES")
        assert environment == saved
    assert environment == parent


def test_inherited_gateway_markers_do_not_disable_storage_restoration(storage_sandbox, tmp_path):
    kernel_api = runpy.run_path(str(ROOT / "scripts/master_deerflow_run.py"))["kernel_api"]
    environment = storage_sandbox.environment
    environment.update(CEO_DEERFLOW_DEEPSEEK_LIVE="1", CEO_DEERFLOW_ATTEMPT_ID="prior",
                       DEER_FLOW_PROJECT_ROOT=str(tmp_path))
    parent = environment.copy()
    with kernel_api(tmp_path):
        assert_isolated(environment, tmp_path, "CEO_AGENT_DB", "CEO_AGENT_WORKSPACES")
    assert environment == parent


def test_failed_child_setup_restores_parent_storage(storage_sandbox, tmp_path):
    script = runpy.run_path(str(ROOT / "scripts/master_deerflow_run.py"))
    parent = storage_sandbox.environment.copy()
    # The sandbox ledger cannot authorize a live process.
    with pytest.raises(ValueError, match="existing project ledger"):
        with script["kernel_api"](tmp_path):
            script["configure_child"](tmp_path, "rejected")
    assert storage_sandbox.environment == parent


@pytest.mark.parametrize("inherited_markers", [False, True])
def test_deerflow_kernel_exit_retains_the_configured_child_environment(
        storage_sandbox, tmp_path, inherited_markers):
    script = runpy.run_path(str(ROOT / "scripts/master_deerflow_run.py"))
    directory = tmp_path / "deerflow"
    directory.mkdir()
    if inherited_markers:
        storage_sandbox.environment.update(CEO_DEERFLOW_DEEPSEEK_LIVE="1",
                                           CEO_DEERFLOW_ATTEMPT_ID="synthetic-attempt",
                                           DEER_FLOW_PROJECT_ROOT=str(directory))
    parent_ledger = storage_sandbox.environment["CEO_AGENT_LEDGER"]

    def fake_limits():
        assert os.environ["CEO_AGENT_LEDGER"] == parent_ledger
        return {"CEO_AGENT_MAX_REQUESTS": "5", "CEO_AGENT_MAX_TOKENS": "500"}

    configure_child = script["configure_child"]
    storage_sandbox.patch.setitem(configure_child.__globals__, "live_limits", fake_limits)
    with script["kernel_api"](directory):
        configure_child(directory, "synthetic-attempt")

    environment = storage_sandbox.environment
    assert_isolated(environment, directory, "CEO_AGENT_DB", "CEO_AGENT_ARTIFACTS",
                    "CEO_AGENT_BACKUPS", "CEO_AGENT_WORKSPACES")
    assert "PGHOST" not in environment
    assert "CEO_AGENT_LEDGER" not in environment


def test_lab_chooses_temporary_sqlite_before_initializing_store(storage_sandbox, request, tmp_path):
    request.getfixturevalue("lab")

    assert storage_sandbox.stores
    for environment in storage_sandbox.stores:
        assert_isolated(environment, tmp_path, "CEO_AGENT_DB", "CEO_AGENT_ARTIFACTS",
                        "CEO_AGENT_WORKSPACES", "CEO_AGENT_BACKUPS", "CEO_AGENT_LEDGER")


def test_check_runner_isolates_storage_for_each_child(storage_sandbox, tmp_path):
    source = ROOT / "scripts/v2_check.py"
    checkout = tmp_path / "checkout"
    script = checkout / "scripts" / source.name
    script.parent.mkdir(parents=True)
    script.write_bytes(source.read_bytes())
    child_environments = []

    def fake_run(command, *, env, **kwargs):
        assert command == ["synthetic-check"]
        child_environments.append(env.copy())
        return SimpleNamespace(returncode=0)

    patch = storage_sandbox.patch
    patch.setattr(subprocess, "run", fake_run)
    parent_environment = storage_sandbox.environment.copy()
    with (io.TextIOWrapper(io.BytesIO()) as stdout,
          io.TextIOWrapper(io.BytesIO()) as stderr,
          pytest.MonkeyPatch.context() as console):
        console.setattr(sys, "stdout", stdout)
        console.setattr(sys, "stderr", stderr)
        for name in ("first", "second"):
            console.setattr(sys, "argv", [str(script), name, "--", "synthetic-check"])
            with pytest.raises(SystemExit) as exited:
                runpy.run_path(str(script), run_name="__main__")
            assert exited.value.code == 0

    assert storage_sandbox.environment == parent_environment
    assert len(child_environments) == 2
    child_directories = []
    for environment in child_environments:
        directory = Path(environment["TMPDIR"]).resolve()
        assert directory.is_relative_to(checkout)
        assert_isolated(environment, directory, "CEO_AGENT_DB", "CEO_AGENT_ARTIFACTS",
                        "CEO_AGENT_LEDGER", "CEO_AGENT_BACKUPS", "CEO_AGENT_WORKSPACES", "TEMP", "TMP")
        child_directories.append(directory)
    assert child_directories[0] != child_directories[1]
