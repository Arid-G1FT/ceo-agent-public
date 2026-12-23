"""Admission for the local engineering workflow, not general V2 host eligibility.

A public capability declaration describes a caller. Only the locally installed
controller can supply a private seat verifier. No registry writes via RPC,
environment variables, module paths, capability declarations or persisted receipts.
"""
from types import MappingProxyType
from typing import Protocol

from fastapi import HTTPException
from .native_original_binding import original_binding


class PrivateSeatVerifier(Protocol):
    harness: str

    def matches_roster(self, team, declarations: list[dict]) -> bool: ...
    def confirmed(self, team) -> bool: ...


class _CodexPrivateSeats:
    harness = "codex"

    def matches_roster(self, team, declarations):
        # Structural only; reconciling a disconnected channel must not reconnect it.
        if not declarations or not getattr(team, "client", None):
            return False
        identities = [p["identity"] for p in declarations]
        sessions = [i["provider_session_id"] for i in identities]
        return (all(i["harness"] == self.harness for i in identities)
                and len(set(sessions)) == len(sessions)
                and len({i["agent_id"] for i in identities}) == len(sessions)
                and sessions[0] == team.root
                and team.client.threads == {p["identity"]["provider_session_id"]: p["model"]
                                            for p in declarations[1:]})

    def confirmed(self, team):
        # Existing transport checks exact account and the current isolated threads.
        return bool(team.live() and team.client.confirmed())


CODEX: PrivateSeatVerifier = _CodexPrivateSeats()
class _DshPrivateSeats:
    harness = "dsh"

    def matches_roster(self, team, declarations):
        from .dsh_native_team import DshPrivateVerifier
        return DshPrivateVerifier().matches_roster(team, declarations)

    def confirmed(self, team):
        from .dsh_native_team import DshPrivateVerifier
        return DshPrivateVerifier().confirmed(team)


DSH: PrivateSeatVerifier = _DshPrivateSeats()
_DRIVERS = MappingProxyType({CODEX.harness: CODEX, DSH.harness: DSH})


def installed(driver) -> PrivateSeatVerifier:
    if not any(driver is installed for installed in _DRIVERS.values()):
        raise HTTPException(403, "no supported private engineering seat verifier")
    return driver


def controller_driver(team) -> PrivateSeatVerifier:
    # The composition root sets this object, never resolve by caller-supplied harness name.
    return installed(getattr(team, "seat_verifier", None))


def source_stamp(driver):
    """Keep old Codex receipt bytes unchanged. A different reviewed source has an explicit format."""
    driver = installed(driver)
    return {} if driver is CODEX else {"seat_source_v1": driver.harness}


def recorded_driver(record):
    """Existing unmarked native receipts belong exclusively to the original Codex protocol."""
    if "seat_source_v1" not in record:
        return CODEX
    harness = record["seat_source_v1"]
    if not isinstance(harness, str) or harness == CODEX.harness or harness not in _DRIVERS:
        raise HTTPException(403, "unsupported recorded engineering seat source")
    return _DRIVERS[harness]


def charter_provider(state):
    """A charter cannot select DSH: only the service-approved original admission record can."""
    binding = original_binding(state.get("engineering", {}))
    return recorded_driver(binding).harness if binding else CODEX.harness


def confirmed(team):
    return controller_driver(team).confirmed(team)


def require_supported_roster(people, *, team=None):
    """Necessary precondition for *planning*; never authenticates an actor or grants write."""
    people = list(people)
    harnesses = {p["identity"]["harness"] for p in people}
    if len(harnesses) != 1:
        raise HTTPException(403, "MIXED_OR_MISSING_PRIVATE_ENGINEERING_PROVIDER")
    harness = harnesses.pop()
    if harness == DSH.harness:
        # No public DSH declaration or plugin identity is promoted by installing a driver.
        if (team is None or controller_driver(team) is not DSH or not DSH.matches_roster(team, people)
                or not DSH.confirmed(team)):
            raise HTTPException(403, "DSH_RUNTIME_OBSERVATION_NOT_PRIVATE_SEAT_PROOF")
    if harness not in _DRIVERS:
        reasons = {"dsh": "DSH_RUNTIME_OBSERVATION_NOT_PRIVATE_SEAT_PROOF",
                   "dot": "DOT_NO_KERNEL_VERIFIABLE_PER_SEAT_CALLER"}
        raise HTTPException(403, reasons.get(harness, "NO_PRIVATE_ENGINEERING_ADAPTER"))


def catalog():
    """Static adapter facts. Deliberately takes no project, provider, identity or credential."""
    return {
        "schema_version": "engineering-seat-providers/v1",
        "scope": "LOCAL_NATIVE_ENGINEERING_ONLY",
        "session_verified": False, "write_authority": "NONE",
        "providers": [
            {"harness": CODEX.harness, "identity_source": "PINNED_PRIVATE_APP_SERVER",
             "admission": "REQUIRES_LIVE_BOUND_ROSTER_AND_OWNER_SCOPE"},
            {"harness": "dsh", "identity_source": "TOOL_RUN_CONTEXT_AGENT_ID_LOCAL_OBSERVATION",
             "admission": "REQUIRES_PINNED_PRIVATE_SDK_ROSTER_OWNER_SCOPE_AND_EXTERNAL_GRANT"},
            {"harness": "dot", "identity_source": "NO_KERNEL_VERIFIABLE_PER_SEAT_CALLER",
             "admission": "NO_INDEPENDENT_PRIVATE_SEAT_VERIFIER"},
        ],
        "unlisted_harness": "NO_PRIVATE_ENGINEERING_ADAPTER",
    }
