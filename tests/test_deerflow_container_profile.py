from uuid import UUID

import pytest

from adapters.executors.deerflow.container_profile import ContainerProfile


ATTEMPT = "4ee458b9-539d-49cd-ab01-0029e9d72513"
INSTANCE = "a1e34d2a-4ccd-462a-b789-d62980110f79"
IMAGE = "sha256:" + "b" * 64
PYTHON = "/opt/backend/.venv/bin/python"
ENTRY = "/opt/ceo/scripts/deerflow_container_entry.py"
IMAGE_ENV = ("PATH=/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", "LANG=C.UTF-8")
TMPFS = "rw,nosuid,nodev,noexec,size=268435456,nr_inodes=8192,uid=65532,gid=65532,mode=0700"
SYSTEM_PATHS = {
    "MaskedPaths": (
        "/proc/acpi", "/proc/asound", "/proc/interrupts", "/proc/kcore", "/proc/keys",
        "/proc/latency_stats", "/proc/sched_debug", "/proc/scsi", "/proc/timer_list",
        "/proc/timer_stats", "/sys/devices/virtual/powercap", "/sys/firmware",
    ),
    "ReadonlyPaths": ("/proc/bus", "/proc/fs", "/proc/irq", "/proc/sys", "/proc/sysrq-trigger"),
}


@pytest.fixture
def profile():
    return ContainerProfile(IMAGE, ATTEMPT, INSTANCE, image_env=IMAGE_ENV)


@pytest.fixture
def inspection():
    # Docker inspect separates the immutable image ID, launch config, host
    # config, and actual runtime networking/mounts.
    return {
        "Id": "a" * 64,
        "Image": IMAGE,
        "Name": "/ceo-deerflow-" + INSTANCE,
        "Path": PYTHON,
        "Args": ["-B", ENTRY],
        "State": {"Status": "created", "Running": False, "Paused": False, "Restarting": False, "Dead": False},
        "Config": {
            "Image": IMAGE,
            "User": "65532:65532",
            "WorkingDir": "/work",
            "Entrypoint": [PYTHON],
            "Cmd": ["-B", ENTRY],
            "Healthcheck": {"Test": ["NONE"]},
            "OpenStdin": False,
            "StdinOnce": False,
            "Tty": False,
            "Volumes": None,
            "ExposedPorts": None,
            "Env": [
                "LANG=C.UTF-8",
                "HOME=/work",
                "DEER_FLOW_HOME=/work/home",
                "PATH=/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
                "PYTHONPATH=/opt/ceo:/opt/backend",
                "TMPDIR=/work",
                "PYTHONDONTWRITEBYTECODE=1",
                "DEER_FLOW_CONFIG_PATH=/opt/ceo/deerflow-config.json",
            ],
            "Labels": {
                "ceo-agent.attempt": ATTEMPT,
                "ceo-agent.instance": INSTANCE,
                "ceo-agent.profile": "deerflow-container-v1",
            },
        },
        "HostConfig": {
            "NetworkMode": "none",
            "IpcMode": "none",
            "CgroupnsMode": "private",
            "PidMode": "",
            "UTSMode": "",
            "UsernsMode": "",
            "Runtime": "runc",
            "Privileged": False,
            "ReadonlyRootfs": True,
            "CapAdd": None,
            "CapDrop": ["ALL"],
            "SecurityOpt": ["no-new-privileges:true"],
            "PidsLimit": 128,
            "Memory": 1_610_612_736,
            "MemorySwap": 1_610_612_736,
            "NanoCpus": 1_000_000_000,
            "LogConfig": {"Type": "none", "Config": {}},
            "Ulimits": [{"Name": "core", "Hard": 0, "Soft": 0}],
            "Tmpfs": {"/work": TMPFS},
            "PortBindings": {},
            "PublishAllPorts": False,
            "Binds": None,
            "Mounts": None,
            "VolumesFrom": None,
            "Devices": [],
            "DeviceRequests": None,
            "DeviceCgroupRules": None,
            "GroupAdd": None,
            "RestartPolicy": {"Name": "no", "MaximumRetryCount": 0},
            "AutoRemove": False,
            **{field: list(paths) for field, paths in SYSTEM_PATHS.items()},
        },
        "Mounts": [],
        "NetworkSettings": {"Ports": {}, "Networks": {"none": {}}},
    }


def test_creates_fixed_profile_without_host_access(profile):
    args = profile.create_args()
    assert args[-3:] == [IMAGE, "-B", ENTRY]
    options = iter(args[:-3])
    parsed = {}
    for flag in options:
        parsed.setdefault(flag, []).append(True if flag in ("--read-only", "--no-healthcheck") else next(options))
    assert parsed == {
        "--name": ["ceo-deerflow-" + INSTANCE],
        "--pull": ["never"],
        "--label": ["ceo-agent.attempt=" + ATTEMPT, "ceo-agent.instance=" + INSTANCE,
                    "ceo-agent.profile=deerflow-container-v1"],
        "--user": ["65532:65532"],
        "--read-only": [True],
        "--network": ["none"],
        "--ipc": ["none"],
        "--cgroupns": ["private"],
        "--cap-drop": ["ALL"],
        "--security-opt": ["no-new-privileges:true"],
        "--pids-limit": ["128"],
        "--memory": ["1536m"],
        "--memory-swap": ["1536m"],
        "--cpus": ["1"],
        "--log-driver": ["none"],
        "--ulimit": ["core=0"],
        "--tmpfs": ["/work:" + TMPFS],
        "--restart": ["no"],
        "--no-healthcheck": [True],
        "--workdir": ["/work"],
        "--entrypoint": [PYTHON],
        "--env": ["HOME=/work", "TMPDIR=/work", "PYTHONDONTWRITEBYTECODE=1", "DEER_FLOW_HOME=/work/home",
                  "DEER_FLOW_CONFIG_PATH=/opt/ceo/deerflow-config.json", "PYTHONPATH=/opt/ceo:/opt/backend"],
    }


def test_inspects_created_and_running_container(profile, inspection):
    profile.validate_inspect(inspection)
    inspection["State"].update(Status="running", Running=True)
    profile.validate_inspect(inspection)


@pytest.mark.parametrize(("image", "attempt", "instance"), [
    ("python:3.12", ATTEMPT, INSTANCE),
    ("sha256:abcd", ATTEMPT, INSTANCE),
    (IMAGE, ATTEMPT.upper(), INSTANCE),
    (IMAGE, ATTEMPT, UUID(INSTANCE)),
])
def test_rejects_unpinned_or_noncanonical_identity(image, attempt, instance):
    with pytest.raises(ValueError):
        ContainerProfile(image, attempt, instance)


@pytest.mark.parametrize("image_env", [
    ("LD_PRELOAD=/work/unapproved.so",),
    ("PYTHONPATH=/work/unapproved",),
    ("PATH=/work:/usr/bin",),
    ("LANG=C.UTF-8", "LANG=C.UTF-8"),
    ("PYTHON_SHA256=unchecked",),
])
def test_rejects_unsafe_image_environment(image_env):
    with pytest.raises(ValueError):
        ContainerProfile(IMAGE, ATTEMPT, INSTANCE, image_env=image_env)


@pytest.mark.parametrize(("path", "value"), [
    (("Id",), "a" * 12),
    (("Image",), "sha256:" + "c" * 64),
    (("Name",), "/clashing-name"),
    (("Path",), "/bin/sh"),
    (("Args",), ["-c", "pass"]),
    (("State", "Status"), "exited"),
    (("State", "Running"), True),
    (("Config", "User"), "root"),
    (("Config", "Cmd"), ["-c", "pass"]),
    (("Config", "Healthcheck"), {"Test": ["CMD", "/bin/sh"]}),
    (("Config", "Volumes"), {"/var/run": {}}),
    (("Config", "ExposedPorts"), {"8080/tcp": {}}),
    (("Config", "Env"), ["PATH=/bin", "UNKNOWN_FIXTURE=unexpected"]),
    (("Config", "Labels", "ceo-agent.instance"), ATTEMPT),
    (("HostConfig", "Privileged"), True),
    (("HostConfig", "NetworkMode"), "host"),
    (("HostConfig", "IpcMode"), "host"),
    (("HostConfig", "CgroupnsMode"), "host"),
    (("HostConfig", "PidMode"), "host"),
    (("HostConfig", "ReadonlyRootfs"), False),
    (("HostConfig", "CapDrop"), []),
    (("HostConfig", "CapAdd"), ["SYS_ADMIN"]),
    (("HostConfig", "SecurityOpt"), ["no-new-privileges:true", "seccomp=unconfined"]),
    (("HostConfig", "PidsLimit"), 0),
    (("HostConfig", "Memory"), 0),
    (("HostConfig", "MemorySwap"), -1),
    (("HostConfig", "NanoCpus"), 0),
    (("HostConfig", "LogConfig"), {"Type": "json-file", "Config": {}}),
    (("HostConfig", "Ulimits"), [{"Name": "core", "Hard": 1, "Soft": 0}]),
    (("HostConfig", "Tmpfs"), {"/work": TMPFS.replace("noexec", "exec")}),
    (("HostConfig", "Tmpfs"), {"/work": TMPFS, "/tmp": "rw"}),
    (("HostConfig", "Binds"), ["/var/run/docker.sock:/var/run/docker.sock"]),
    (("HostConfig", "VolumesFrom"), ["unrelated-container"]),
    (("HostConfig", "Devices"), [{"PathOnHost": "/dev/sda"}]),
    (("HostConfig", "DeviceRequests"), [{"Driver": "nvidia"}]),
    (("HostConfig", "RestartPolicy"), {"Name": "always", "MaximumRetryCount": 0}),
    (("HostConfig", "PortBindings"), {"8080/tcp": [{"HostPort": "8080"}]}),
    (("Mounts",), [{"Type": "bind", "Source": "/var/run/docker.sock", "Destination": "/var/run/docker.sock"}]),
    (("NetworkSettings", "Networks"), {"none": {}, "bridge": {}}),
])
def test_rejects_mismatched_inspection(profile, inspection, path, value):
    field = inspection
    for key in path[:-1]:
        field = field[key]
    field[path[-1]] = value
    with pytest.raises(ValueError):
        profile.validate_inspect(inspection)


@pytest.mark.parametrize("item", ["HOME=/work", "HOME=/unapproved", "UNKNOWN_FIXTURE=unexpected", "PATH=/bin"])
def test_rejects_duplicate_or_extra_inspect_environment(profile, inspection, item):
    inspection["Config"]["Env"].append(item)
    with pytest.raises(ValueError):
        profile.validate_inspect(inspection)


def test_rejects_missing_isolation_inspection(profile, inspection):
    del inspection["HostConfig"]["SecurityOpt"]
    with pytest.raises(ValueError):
        profile.validate_inspect(inspection)


@pytest.mark.parametrize("field", SYSTEM_PATHS)
def test_rejects_unreported_system_paths(profile, inspection, field):
    del inspection["HostConfig"][field]
    with pytest.raises(ValueError, match=field):
        profile.validate_inspect(inspection)


@pytest.mark.parametrize("field", SYSTEM_PATHS)
@pytest.mark.parametrize("paths", [None, []])
def test_rejects_no_system_path_protection(profile, inspection, field, paths):
    inspection["HostConfig"][field] = paths
    with pytest.raises(ValueError, match=field):
        profile.validate_inspect(inspection)


@pytest.mark.parametrize(("field", "path"), [
    (field, path) for field, paths in SYSTEM_PATHS.items() for path in paths
])
def test_rejects_each_missing_system_path(profile, inspection, field, path):
    inspection["HostConfig"][field].remove(path)
    with pytest.raises(ValueError, match=field):
        profile.validate_inspect(inspection)
