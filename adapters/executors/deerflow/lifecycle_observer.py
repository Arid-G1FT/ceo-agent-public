"""Public diagnostics for a single locally supervised Gateway. No lookup initializes a sandbox."""
import hashlib
import os
from pathlib import Path
import stat
from uuid import UUID

_observation = None


class ScopedLeaseObservation:
    def __init__(self, attempt_id):
        self.attempt_id = attempt_id
        self.owner = self.manager = None
        self.runtime_observed = self.was_bound = self.ambiguous = False

    def note(self, runtime):
        from deerflow.sandbox.lease import get_sandbox_lease_manager, sandbox_lease_owner
        from deerflow.sandbox.local import LocalSandboxProvider
        from deerflow.sandbox.sandbox_provider import get_initialized_sandbox_provider

        ctx = runtime.context or {}
        thread = ctx.get("thread_id") or runtime.config.get("configurable", {}).get("thread_id")
        if thread != self.attempt_id:
            self.ambiguous = True
            return
        self.runtime_observed = True
        provider = get_initialized_sandbox_provider()
        owner = sandbox_lease_owner(ctx)
        if provider is None or not owner:
            return
        if type(provider) is not LocalSandboxProvider or (self.owner and self.owner != owner):
            self.ambiguous = True
            return
        self.owner = owner
        self.manager = get_sandbox_lease_manager(provider)
        self.was_bound |= self.manager.binding_for(owner) is not None

    def read(self):
        from deerflow.sandbox.sandbox_provider import get_initialized_sandbox_provider

        provider = get_initialized_sandbox_provider()
        known = not self.ambiguous and self.owner is not None and self.manager is not None
        return {"provider_shutdown": provider is None, "runtime_observed": self.runtime_observed and not self.ambiguous,
                "owner_hash": hashlib.sha256(self.owner.encode()).hexdigest() if known else None,
                "was_bound": self.was_bound and known, "binding_after": self.manager.binding_for(self.owner) is not None if known else None}


def begin_observation(attempt_id):
    global _observation
    if _observation is not None:
        raise ValueError("One resource observer per dedicated process")
    _observation = ScopedLeaseObservation(attempt_id)
    return _observation


def note_tool_runtime(runtime):
    if _observation is not None:
        _observation.note(runtime)


def reclaim_empty_scratch(home, attempt_id):
    """Remove only empty staging/workspace directories under the exact owned thread."""
    if str(UUID(attempt_id)) != attempt_id:
        raise ValueError("Expected one canonical owned Attempt")
    home = Path(home).absolute()
    thread = home / "users" / "default" / "threads" / attempt_id
    outcome = "EMPTY"
    for path in (thread / "ceo-output-staging", thread / "user-data/workspace"):
        try:
            current = home
            for part in path.relative_to(home).parts:
                current /= part
                info = current.lstat()
                if (not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                        or current.is_symlink()):
                    return "UNAVAILABLE"
            if path.resolve() != path:
                return "UNAVAILABLE"
            if any(path.iterdir()):
                outcome = "PRESERVED_NONEMPTY"
            else:
                os.rmdir(path)
        except FileNotFoundError:
            pass
        except OSError:
            return "UNAVAILABLE"
    return outcome
