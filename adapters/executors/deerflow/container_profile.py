"""Build and verify the fixed Docker configuration for a DeerFlow attempt."""

from dataclasses import dataclass, replace
from hashlib import sha256
import json
import re
from uuid import UUID


_USER = "65532:65532"
_PYTHON = "/opt/backend/.venv/bin/python"
_COMMAND = ("-B", "/opt/ceo/scripts/deerflow_container_entry.py")
_WORK = "/work"
_TMPFS = "rw,nosuid,nodev,noexec,size=268435456,nr_inodes=8192,uid=65532,gid=65532,mode=0700"
_SECURITY_OPT = "no-new-privileges:true"
_PIDS = 128
_MEMORY_MIB = 1536
_MEMORY = _MEMORY_MIB * 1024 * 1024
_RUN_ENV = (
    "HOME=/work",
    "TMPDIR=/work",
    "PYTHONDONTWRITEBYTECODE=1",
    "DEER_FLOW_HOME=/work/home",
    "DEER_FLOW_CONFIG_PATH=/opt/ceo/deerflow-config.json",
    "PYTHONPATH=/opt/ceo:/opt/backend",
)
_IMAGE_ENV = {
    "PATH": r"/(?:usr/local/(?:s?bin)|usr/(?:s?bin)|s?bin)(?::/(?:usr/local/(?:s?bin)|usr/(?:s?bin)|s?bin))*",
    "LANG": r"C\.UTF-8",
    "GPG_KEY": r"[0-9A-F]{40}",
    "PYTHON_VERSION": r"3\.12\.[0-9]+",
    "PYTHON_SHA256": r"[a-f0-9]{64}",
}
_SYSTEM_PATHS = {
    "MaskedPaths": {
        "/proc/acpi", "/proc/asound", "/proc/interrupts", "/proc/kcore", "/proc/keys",
        "/proc/latency_stats", "/proc/sched_debug", "/proc/scsi", "/proc/timer_list",
        "/proc/timer_stats", "/sys/devices/virtual/powercap", "/sys/firmware",
    },
    "ReadonlyPaths": {"/proc/bus", "/proc/fs", "/proc/irq", "/proc/sys", "/proc/sysrq-trigger"},
}


def _matches(value, pattern):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def _canonical_uuid(value):
    try:
        return isinstance(value, str) and str(UUID(value)) == value
    except ValueError:
        return False


def _section(document, field):
    value = document.get(field)
    if not isinstance(value, dict):
        raise ValueError(f"Invalid Docker inspect {field}")
    return value


def _verify(section, actual, expected):
    for key, value in expected.items():
        observed = actual.get(key)
        if type(observed) is not type(value) or observed != value:
            raise ValueError(f"Unexpected Docker inspect {section}.{key}")


def _verify_empty(section, actual, fields, empty):
    for key in fields:
        if actual.get(key) not in (None, empty):
            raise ValueError(f"Unexpected Docker inspect {section}.{key}")


@dataclass(frozen=True)
class ContainerProfile:
    image_id: str
    attempt_id: str
    instance_id: str
    image_env: tuple[str, ...] = ()

    def __post_init__(self):
        if not _matches(self.image_id, r"sha256:[a-f0-9]{64}"):
            raise ValueError("Expected a full Docker image ID")
        if not all(_canonical_uuid(value) for value in (self.attempt_id, self.instance_id)):
            raise ValueError("Expected canonical Attempt and container instance UUIDs")
        if not isinstance(self.image_env, tuple):
            raise ValueError("Expected an inspected image environment tuple")
        names = set()
        for item in self.image_env:
            name, _, value = item.partition("=") if isinstance(item, str) else ("", "", "")
            if name in names or name not in _IMAGE_ENV or not _matches(value, _IMAGE_ENV[name]):
                raise ValueError("Unexpected Docker image environment")
            names.add(name)

    @property
    def name(self):
        return "ceo-deerflow-" + self.instance_id

    @property
    def labels(self):
        return {
            "ceo-agent.attempt": self.attempt_id,
            "ceo-agent.instance": self.instance_id,
            "ceo-agent.profile": "deerflow-container-v1",
        }

    def template_sha256(self) -> str:
        template = replace(self, attempt_id="00000000-0000-0000-0000-000000000000",
                           instance_id="00000000-0000-0000-0000-000000000001")
        frozen = {"image_id": self.image_id, "create_args": template.create_args(), "image_env": sorted(self.image_env)}
        encoded = json.dumps(frozen, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        return sha256(encoded.encode("utf8")).hexdigest()

    def create_args(self) -> list[str]:
        args = [
            "--name", self.name, "--pull", "never", "--user", _USER, "--read-only",
            "--network", "none", "--ipc", "none", "--cgroupns", "private",
            "--cap-drop", "ALL", "--security-opt", _SECURITY_OPT, "--pids-limit", str(_PIDS),
            "--memory", f"{_MEMORY_MIB}m", "--memory-swap", f"{_MEMORY_MIB}m", "--cpus", "1",
            "--log-driver", "none", "--ulimit", "core=0", "--tmpfs", f"{_WORK}:{_TMPFS}",
            "--restart", "no", "--no-healthcheck", "--workdir", _WORK, "--entrypoint", _PYTHON,
        ]
        for key, value in self.labels.items():
            args.extend(("--label", f"{key}={value}"))
        for value in _RUN_ENV:
            args.extend(("--env", value))
        args.extend((self.image_id, *_COMMAND))
        return args

    def validate_inspect(self, document: dict) -> None:
        """Reject an unexpected create or running configuration before any dispatch."""
        if not isinstance(document, dict) or not _matches(document.get("Id"), r"[a-f0-9]{64}"):
            raise ValueError("Expected a full Docker container ID in inspect")
        _verify("container", document, {
            "Image": self.image_id, "Name": "/" + self.name, "Path": _PYTHON,
            "Args": list(_COMMAND), "Mounts": [],
        })

        state = _section(document, "State")
        status = state.get("Status")
        if status not in ("created", "running"):
            raise ValueError("Unexpected Docker inspect State.Status")
        _verify("State", state, {
            "Running": status == "running", "Paused": False, "Restarting": False, "Dead": False,
        })

        config = _section(document, "Config")
        _verify("Config", config, {
            "Image": self.image_id, "User": _USER, "WorkingDir": _WORK, "Entrypoint": [_PYTHON],
            "Cmd": list(_COMMAND), "Healthcheck": {"Test": ["NONE"]}, "OpenStdin": False,
            "StdinOnce": False, "Tty": False, "Labels": self.labels,
        })
        _verify_empty("Config", config, ("Volumes", "ExposedPorts"), {})
        env = config.get("Env")
        if (not isinstance(env, list) or not all(isinstance(item, str) for item in env)
                or sorted(env) != sorted((*self.image_env, *_RUN_ENV))):
            raise ValueError("Unexpected Docker inspect Config.Env")

        host = _section(document, "HostConfig")
        _verify("HostConfig", host, {
            "NetworkMode": "none", "IpcMode": "none", "CgroupnsMode": "private", "PidMode": "",
            "UTSMode": "", "UsernsMode": "", "Runtime": "runc", "Privileged": False,
            "ReadonlyRootfs": True, "CapDrop": ["ALL"], "SecurityOpt": [_SECURITY_OPT],
            "PidsLimit": _PIDS, "Memory": _MEMORY, "MemorySwap": _MEMORY, "NanoCpus": 1_000_000_000,
            "LogConfig": {"Type": "none", "Config": {}}, "Tmpfs": {_WORK: _TMPFS},
            "PublishAllPorts": False, "AutoRemove": False,
        })
        _verify_empty("HostConfig", host, (
            "Binds", "Mounts", "VolumesFrom", "Devices", "DeviceRequests", "DeviceCgroupRules",
            "CapAdd", "GroupAdd", "Links", "ExtraHosts",
        ), [])
        _verify_empty("HostConfig", host, ("PortBindings", "Sysctls"), {})
        _verify_empty("HostConfig", host, ("Init", "OomKillDisable"), False)
        _verify("RestartPolicy", _section(host, "RestartPolicy"), {"Name": "no", "MaximumRetryCount": 0})
        for field, required in _SYSTEM_PATHS.items():
            paths = host.get(field)
            if (not isinstance(paths, list) or not all(isinstance(path, str) for path in paths)
                    or not required.issubset(paths)):
                raise ValueError(f"Unexpected Docker inspect HostConfig.{field}")

        limits = host.get("Ulimits")
        if not isinstance(limits, list) or len(limits) != 1 or not isinstance(limits[0], dict):
            raise ValueError("Unexpected Docker inspect HostConfig.Ulimits")
        _verify("Ulimits", limits[0], {"Name": "core", "Hard": 0, "Soft": 0})

        network = _section(document, "NetworkSettings")
        _verify_empty("NetworkSettings", network, ("Ports",), {})
        endpoints = _section(network, "Networks")
        if not endpoints and status == "created":
            return
        if set(endpoints) != {"none"}:
            raise ValueError("Unexpected Docker inspect NetworkSettings.Networks")
        endpoint = _section(endpoints, "none")
        _verify_empty("none", endpoint, ("IPAddress", "Gateway", "GlobalIPv6Address", "IPv6Gateway"), "")
        _verify_empty("none", endpoint, ("IPPrefixLen", "GlobalIPv6PrefixLen"), 0)
