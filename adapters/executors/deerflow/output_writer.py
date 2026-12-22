"""Publish only whole, previously approved UTF-8 files in one dedicated thread."""
import csv
import hashlib
import io
import json
import os
from contextlib import ExitStack
from pathlib import Path
import stat
from uuid import UUID, uuid4

from packages.contracts.deerflow import writer_files
from packages.contracts.secrets import contains_secret

POLICY_ENV = "CEO_AGENT_DEERFLOW_OUTPUT_POLICY"


def thread_outputs(home, attempt):
    if str(UUID(attempt)) != attempt:
        raise ValueError("Invalid owned Attempt")
    return Path(home) / "users" / "default" / "threads" / attempt / "user-data" / "outputs"


def check_writer_profile(config):
    auth = config.get("authorization", {})
    provider = auth.get("provider", {})
    roles = provider.get("config", {}).get("roles", {})
    tools = config.get("tools", [])
    if (auth.get("enabled") is not True or auth.get("fail_closed") is not True or auth.get("default_role") != "user"
            or provider.get("use") != "deerflow.authz.rbac:RbacAuthorizationProvider" or set(roles) != {"user", "admin"}
            or config.get("sandbox", {}).get("allow_host_bash") is not False or len(tools) != 1
            or tools[0].get("name") != "write_approved_file"
            or tools[0].get("use") != "adapters.executors.deerflow.approved_files:write_approved_file"):
        raise ValueError("Dedicated writer needs its restricted two-tool Gateway profile")
    for role in roles.values():
        if (set(role.get("tools", {}).get("allow", [])) != {"write_approved_file", "present_files"}
                or any(role.get(scope, {}).get("allow") != [] for scope in ("mcp_servers", "skills", "plugin_actions", "plugin_management"))
                or role.get("sandbox", {}).get("allow") is not False):
            raise ValueError("Dedicated writer profile permits capabilities outside this work order")


def _pin_windows_dir(path, stack):
    # Exclude FILE_SHARE_DELETE for the lifetime of this operation. Every pinned
    # ancestor keeps its name while a file is staged and atomically published.
    import ctypes
    from ctypes import wintypes

    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    api.CreateFileW.restype = wintypes.HANDLE
    api.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = api.CreateFileW(str(path), 0, 3, None, 3, 0x02000000 | 0x00200000, None)
    if handle == ctypes.c_void_p(-1).value:
        raise OSError(ctypes.get_last_error(), "Cannot pin the approved output directory")
    stack.callback(api.CloseHandle, handle)
    status = path.lstat()
    if not stat.S_ISDIR(status.st_mode) or status.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("Linked output directory is outside scope")


def _directory(stack, home, path):
    if os.name == "nt":
        _pin_windows_dir(home, stack)
        current = home
        for part in path.relative_to(home).parts:
            current /= part
            current.mkdir(exist_ok=True)
            _pin_windows_dir(current, stack)
        return None
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    current = os.open(home, flags)
    stack.callback(os.close, current)
    for part in path.relative_to(home).parts:
        try:
            os.mkdir(part, mode=0o700, dir_fd=current)
        except FileExistsError:
            pass
        current = os.open(part, flags, dir_fd=current)
        stack.callback(os.close, current)
    return current


def _publish(home, root, name, raw):
    stage = root.parent.parent / "ceo-output-staging"
    with ExitStack() as stack:
        dst_fd = _directory(stack, home, root)
        src_fd = _directory(stack, home, stage)
        target = root / name if dst_fd is None else name
        temp_name = "output-" + uuid4().hex
        temp = stage / temp_name if src_fd is None else temp_name
        descriptor = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0), 0o600, dir_fd=src_fd)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            try:
                if os.name == "nt":
                    os.rename(temp, target)  # Windows rename refuses an existing destination.
                else:
                    os.link(temp, target, src_dir_fd=src_fd, dst_dir_fd=dst_fd, follow_symlinks=False)
                return
            except FileExistsError:
                found = os.stat(target, dir_fd=dst_fd, follow_symlinks=False)
                if (not stat.S_ISREG(found.st_mode) or found.st_nlink != 1
                        or getattr(found, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                    raise ValueError("Existing output is a link or non-regular file") from None
                if found.st_size != len(raw):
                    raise ValueError("Existing approved file has different content") from None
                fd = os.open(target, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), dir_fd=dst_fd)
                with os.fdopen(fd, "rb") as existing:
                    if not os.path.samestat(found, os.fstat(existing.fileno())) or existing.read(len(raw) + 1) != raw:
                        raise ValueError("Existing approved file has different content") from None
        finally:
            try:
                os.unlink(temp, dir_fd=src_fd)
            except FileNotFoundError:
                pass


def write_bound_output(attempt, runtime_root, name, content):
    binding = os.environ.get(POLICY_ENV)
    if not binding or not os.environ.get("DEER_FLOW_HOME"):
        raise ValueError("Dedicated approved output policy is required")
    policy = json.loads(binding)
    home = Path(os.environ["DEER_FLOW_HOME"])
    root = thread_outputs(home, attempt)
    if (not home.is_absolute() or not home.is_dir() or attempt != policy.get("attempt_id")
            or not runtime_root or Path(runtime_root).resolve() != root.resolve() or Path(policy["root"]) != root):
        raise ValueError("DeerFlow runtime is outside the bound Attempt output directory")
    return publish_approved_output(home, attempt, policy["files"], name, content)


def publish_approved_output(home, attempt, files, name, content):
    root = thread_outputs(home, attempt)
    if files != writer_files(list(files), {k: v["max_bytes"] for k, v in files.items()}, "work-order/v1") or name not in files:
        raise ValueError("Filename or type is outside the approved output manifest")
    if not isinstance(content, str) or not content or "\x00" in content or contains_secret(content):
        raise ValueError("Expected non-secret UTF-8 text")
    raw = content.encode("utf8")
    if len(raw) > files[name]["max_bytes"]:
        raise ValueError("Output exceeds its approved byte limit")
    if files[name]["content_type"] == "text/csv":
        try:
            for _ in csv.reader(io.StringIO(content, newline=""), strict=True):
                pass
        except csv.Error as error:
            raise ValueError("Invalid CSV syntax") from error
    _publish(home, root, name, raw)
    return {"path": "/mnt/user-data/outputs/" + name, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest(),
            "content_type": files[name]["content_type"]}
