"""New Railway SQLite target and release binding, without any real credentials."""
import hashlib
from pathlib import Path
import runpy
from uuid import uuid4

import pytest


@pytest.fixture
def binding():
    root = Path(__file__).resolve().parents[1]
    return runpy.run_path(str(root / "deploy/railway/railway_scope.py"))["release_binding"]


def test_scope_requires_pinned_deployment_and_commit(binding):
    deployment = str(uuid4())
    commit = "a1" * 20
    env = {"RAILWAY_DEPLOYMENT_ID": deployment, "RAILWAY_GIT_COMMIT_SHA": commit,
           "RAILWAY_VOLUME_MOUNT_PATH": "/data"}
    assert binding(env) == (deployment, hashlib.sha256(("railway-git:" + commit).encode()).hexdigest())
    for field in env:
        with pytest.raises(ValueError):
            binding({**env, field: ""})
