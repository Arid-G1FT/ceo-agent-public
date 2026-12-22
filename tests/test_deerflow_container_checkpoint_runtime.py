import pytest

from adapters.executors.deerflow.container_runtime import CommandResult, ContainerRuntimeError
from test_deerflow_container_runtime import runtime, cli, profile, inspection, ID, _bootstrap


@pytest.mark.parametrize("mode", ["checkpoint-quiesce", "checkpoint-status", "checkpoint-native-proof",
                                  "snapshot-export", "restore-begin", "restore-chunk", "restore-finish",
                                  "continuation-permit"])
def test_fixed_checkpoint_operations_require_verified_hash_only_transport(runtime, cli, profile, monkeypatch, mode):
    runtime.create()
    runtime.start()
    if not mode.startswith("restore-"):
        runtime.install({**_bootstrap(profile), "mode": "checkpoint-sales-fixture"})
    original = cli.run
    validated = []

    def run(args, **kwargs):
        if args[0] != "exec":
            return original(args, **kwargs)
        assert args[-1] == mode and kwargs["retain_payload"] is False
        result = CommandResult(0, b'{"accepted":true}', b"")
        kwargs["validate_output"](result)
        return result

    monkeypatch.setattr(cli, "run", run)
    check = lambda result: validated.append(result.stdout)
    assert runtime._exec(mode, expected_container_id=ID, retain_payload=False, validate_output=check)
    assert validated == [b'{"accepted":true}']
    for kwargs in ({"expected_container_id": ID, "validate_output": check},
                   {"retain_payload": False, "validate_output": check},
                   {"expected_container_id": ID, "retain_payload": False}):
        with pytest.raises(ContainerRuntimeError):
            runtime._exec(mode, **kwargs)


def test_restore_cannot_overwrite_an_installed_gateway(runtime, cli, profile):
    runtime.create()
    runtime.start()
    runtime.install({**_bootstrap(profile), "mode": "checkpoint-sales-fixture"})
    with pytest.raises(ContainerRuntimeError):
        runtime._exec("restore-begin", {}, expected_container_id=ID, retain_payload=False, validate_output=lambda result: None)
