"""Auditable planning advice: topology choices never constitute execution authority."""
from services.control_plane.native_admission import original_binding

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


Mode = Literal["solo", "specialists", "parallel"]
Label = Annotated[str, Field(min_length=1, max_length=96, pattern=r"^[^\x00-\x1f]+$")]
Small = Annotated[int, Field(strict=True, ge=1, le=16)]


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    task_family: Label
    model_version: Label
    tools: list[Literal["files", "text"]] = Field(min_length=1, max_length=2)
    size: Literal["small", "medium", "large"]
    independent_units: Small = 1  # Mutually independent work, not the number of tickets.
    max_workers: Small = 1
    risk: Literal["normal", "high"] = "normal"
    specialties: list[Label] = Field(default_factory=list, max_length=16)
    reference_projects: list[UUID] = Field(default_factory=list, max_length=8)
    managed_solo: bool = Field(default=False, strict=True, exclude_if=lambda value: not value)
    share_aggregate: bool = Field(default=False, strict=True)
    preference: Literal["auto", "solo", "specialists", "parallel"] = "auto"

    @model_validator(mode="after")
    def distinct(self):
        if len(set(self.tools)) != len(self.tools) or len({s.casefold() for s in self.specialties}) != len(self.specialties):
            raise ValueError("duplicate skill or tool")
        if len(set(self.reference_projects)) != len(self.reference_projects):
            raise ValueError("duplicate historical project")
        return self


def choose(p, history):
    """Quality first; no inference from a model's brand, cost, or a single success."""
    from services.control_plane.planning import require
    sample = len(history)
    passes = sum(h["first_pass"] for h in history)
    interrupts = sum(h["interrupted"] for h in history)
    defects = sum(h["defects"] for h in history)
    rework = sum(h["rework"] for h in history)
    interventions = sum(h["interventions"] for h in history)
    unattended = sum(h["unattended"] for h in history)
    # Three comparable, independently signed tasks is a minimum, not a confidence interval.
    credible = sample >= 3 and passes == sample and unattended == sample and not (interrupts or defects or rework or interventions)
    declining = bool(history and (defects or rework or interrupts or passes < sample))
    independent = min(p.independent_units, p.max_workers)
    requires_team = p.risk == "high" or bool(p.specialties)
    suggested = ("specialists" if requires_team else "solo" if credible else
                 "parallel" if independent >= 2 and p.size != "small" else
                 "specialists" if declining or p.size != "small" else "solo")
    mode = suggested if p.preference == "auto" else p.preference
    require(mode != "solo" or not requires_team, "requested specialists or high-risk review cannot be removed", 422)
    require(mode != "parallel" or independent >= 2, "parallel work needs independent units and available seats", 422)
    workers = independent if mode == "parallel" else 1
    coordinator = int(mode != "solo")
    # The existing root and the mandatory independent reviewer are listed separately.
    count = 1 + coordinator + workers + 1 + len(p.specialties)
    role = dict(workers=workers, managers=coordinator, experts=len(p.specialties), reviewers=1, root=1)
    reasons = {
        "solo": ("只设一名执行者，不再设负责人；保留独立复核。"
                 if not requires_team else "指定专业会诊或高风险变更不能由一人包办。"),
        "specialists": ("一名执行者落实变更；负责人协调指定专家和独立复核。"
                        if requires_team or declining else "比单人模式多一次负责人交接，只有确有协调需要时采用。"),
        "parallel": (f"可并行的独立工作与资源上限允许 {independent} 名执行者；需要额外联调。"
                     if independent >= 2 else "没有足够的独立工作或可用席位，并行没有依据。"),
    }
    return dict(mode=mode, suggested=suggested, selection="owner" if p.preference != "auto" else "automatic",
                uncertainty="quality_degraded" if declining else "supported" if credible else "insufficient_evidence",
                model_version=p.model_version, task_family=p.task_family, tools=sorted(p.tools),
                cases=sample, first_pass=passes, defects=defects, rework=rework, interrupted=interrupts,
                interventions=interventions, unattended=unattended,
                since=min((h["start"] for h in history), default=None),
                until=max((h["end"] for h in history), default=None),
                review_level="enhanced" if p.risk == "high" else "specialty" if p.specialties else "standard",
                roles=role, total=count, alternatives=reasons, required_specialties=p.specialties, risk=p.risk)


def solo(spec):
    """Never reinterpret a legacy registration or a previously signed two-person roster."""
    return len(spec["executors"]) == 1 and bool(spec.get("staffing"))


def managed_solo_stamp(state):
    """Proposed only for a new single worker plan. A stamp alone never starts execution."""
    from services.control_plane.host_common import fingerprint
    spec, work = state["spec"], state["engineering"]
    if (not solo(spec) or not spec["staffing"].get("managed_solo") or work.get("iteration")
            or not original_binding(work) or work.get("execution_link") or work.get("seat_links")):
        return None
    return fingerprint(["managed-solo/v1", state["project_id"], state["authorization"], state["proposal"],
                        original_binding(work)["digest"], spec["executors"], spec["reviewer"]])


def validate_solo(state, nodes, tasks, assignments):
    from services.control_plane.planning import require
    spec = state["spec"]
    worker, = spec["executors"]
    roots = [n for n in nodes.values() if n.parent is None]
    require(len(nodes) == 2 and len(roots) == 1 and roots[0].profile == "router",
            "single-executor plan requires only root and one worker")
    child, = (n for n in nodes.values() if n.parent is not None)
    require(child.profile == "workflow_worker" and child.parent == roots[0].key and tasks and
            all(t.node == child.key and assignments[k]["receiver"] == worker for k, t in tasks.items())
            and any(t.charter.write for t in tasks.values()), "single-executor worker or scope changed", 403)
    for t in tasks.values():
        c = t.charter
        if c.read or c.write or "files" in c.tools:
            from ..native_admission import charter_provider
            require(c.harness == charter_provider(state) and "files" in c.tools and (c.read or c.write)
                    and {"native_files", "native_tools", "native_network"} <= set(c.require),
                    "scoped native file, tool and network controls required", 403)



def check_independent_frontier(state, tasks, assignments):
    """Validate the declared initial parallel opportunity on actual approved paths; no dispatch here."""
    from pathlib import PureWindowsPath
    from services.control_plane import governance
    from services.control_plane.planning import require
    spec = state["spec"]
    manager, *workers = spec["executors"]
    manager_keys = {k for k, a in assignments.items() if a["receiver"] == manager}
    # Schedule is deliberately not inferred by searching every subset. Require a clear
    # initial wave. Later dependent tasks remain separately governed by the scheduler.
    first = {}
    for k, t in tasks.items():
        worker = assignments[k]["receiver"]
        if worker in workers and set(t.dependencies) <= manager_keys and t.charter.write:
            roots = lambda paths: [PureWindowsPath(*governance.safe_parts(p)) for p in paths]
            reads, writes = first.setdefault(worker, ([], []))
            reads.extend(roots(t.charter.read))
            writes.extend(roots(t.charter.write))
    require(set(first) == set(workers), "parallel recommendation lacks independent writable work for each worker", 422)
    for a, (reads, writes) in first.items():
        for b, (other_reads, other_writes) in first.items():
            if a == b:
                continue
            require(not any(x.is_relative_to(y) or y.is_relative_to(x) for x in writes
                            for y in other_reads + other_writes), "overlapping initial worker workspaces", 422)
