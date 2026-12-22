"""Synthetic host / trusted local operator. No network or model calls."""
from datetime import timedelta

from packages.contracts.schemas import now
from services.control_plane import organization


class Pilot:
    def __init__(self, lab, **settings):
        self.lab = lab
        self.pid = lab.post("/api/v1/projects", {"title": "pilot", "goal": "减少项目输入量",
                            "constraints": ["不得漏传必要约束"]})["project_id"]
        self.people = {k: lab.cap(k) for k in ("lead", "design", "ops", "judge", "developer", "worker")}
        self.ids = {k: v["capability_id"] for k, v in self.people.items()}
        self.spec = {
            "mode": "OFFLINE", "lead": self.ids["lead"], "reviewer": self.ids["judge"],
            "executors": [self.ids[k] for k in ("lead", "design", "developer", "worker")],
            "experts": [{"role": k, "actor": self.ids[k], "sources": refs}
                        for k, refs in [("design", ["brief", "rule"]), ("ops", ["brief", "test"])]],
            "materials": [{"id": k, "version": "1", "summary": text,
                           "kind": "EXPERIMENT" if k == "test" else "FACT"}
                          for k, text in [("brief", "保证业务约束"), ("rule", "佣金规则已变更"),
                                          ("test", "回放显示漏传"), ("lead_only", "SENSITIVE_LEAD_NOTE")]],
            "quality": "保留所有约束，验证结构化回传", "execution_tools": ["text", "files"],
            "execution_budget": {"requests": 20, "tokens": 20000},
            "budget": {"requests": 32, "tokens": 32000, "cash_micros": 0, "max_call_tokens": 1000},
            "expires_at": (now() + timedelta(hours=2)).isoformat(),
            "search_until": (now() + timedelta(hours=1)).isoformat(),
            "target": 3, "max_paths": 4, "duplicate_limit": 2, "roundtable": True, **settings}
        self.base = {"summary": "SECRET_RECOMMENDATION 统一摘要", "mechanisms": ["summary"],
                     "rationale": "项目资料有静态重复", "evidence": ["brief"], "risks": ["版本可能过期"]}
        self.seq = 0

    def run(self, action, **fields):
        return organization.run("planning-" + action, {"pid": self.pid, **fields})

    def start(self):
        return self.run("open", spec=self.spec)

    def view(self, **fields):
        return self.run("view", **fields)

    def book(self, kind, who="lead", key=None):
        self.seq += 1
        return self.run("reserve", kind=kind, actor=self.ids[who], key=key or f"call-{self.seq}")

    def finish(self, ticket, answer, *, spent=8, failure=False):
        return self.run("settle", ticket=ticket["ticket"], actor=ticket["actor"],
                        usage={"input_tokens": spent, "output_tokens": 2, "cash_micros": 0,
                               "ref": "fixture-" + ticket["ticket"]},
                        answer=answer, failed=failure)

    def do(self, kind, answer, who="lead"):
        receipt = self.finish(self.book(kind, who), answer)
        assert receipt["accepted"], receipt
        return receipt

    def baseline(self):
        self.start()
        return self.do("BASELINE", self.base)

    def idea(self, mechanism="dependency", **changes):
        return {"problem": "输入成本高", "mechanism": "按依赖装配材料 " + mechanism,
                "mechanism_key": mechanism, "novelty": "按需更新", "hypothesis": "依赖可追踪",
                "effect": "减少输入量", "value": "节省工时", "delta": "移除重复段落",
                "experiment": "回放一条规则变更", "evidence": ["brief"], **changes}

    def assess(self, **changes):
        work = self.book("ASSESS")
        return self.finish(work, self.rating(work, **changes))

    def rating(self, work, **changes):
        return {"novelty": 4, "difference": 4, "logic": 4, "clarity": 4, "value": 4, "feasibility": 4,
                "different_from": {k: True for k in work["context"]["compare"]},
                "matches_baseline": False, "reason": "可执行", "reconsider": "出现新反例",
                "evidence": ["brief"], **changes}

    def explore(self, mechanism="dependency", **scores):
        card = self.do("EXPLORE", self.idea(mechanism))["ticket"]
        receipt = self.assess(**scores)
        assert receipt["accepted"], receipt
        return card

    def triage(self, reason="SKIP", experts=(), **changes):
        return {"reason": reason, "question": "如何处理规则变更？", "rationale": "不同领域有独立证据",
                "evidence": ["brief"], "invites": [
                    {"actor": self.ids[k], "need": "核查规则", "source": "rule" if k == "design" else "test"}
                    for k in experts], **changes}

    def note(self, **changes):
        return {"position": "核查依赖", "challenge": "规则遗漏", "evidence": ["brief"], "issue": "FACT",
                "reopen": "输入变化时复查", **changes}

    def skip(self):
        self.baseline()
        self.explore()
        return self.do("TRIAGE", self.triage())

    def panel(self):
        self.baseline()
        self.explore()
        return self.do("TRIAGE", self.triage("CONFLICT", ("design", "ops")))

    def proposal(self, receivers=("developer",), dependencies=True):
        view = self.view()
        plan = {"nodes": [], "tasks": []}
        assignments = {}
        for i, name in enumerate(receivers):
            key = f"step{i}"
            plan["nodes"].append({"key": key, "profile": "workflow_worker", "title": name, "mission": "交付",
                                  "reason": "明确责任", "permissions": ["text"], "acceptance": ["核查所有规则"],
                                  "budget": {"requests": 3, "tokens": 2000}})
            plan["tasks"].append({"key": key, "node": key, "title": key, "description": "执行实验",
                                  "dependencies": [f"step{i - 1}"] if i and dependencies else [],
                                  "charter": {"tools": ["text"], "network": "deny"}})
            assignments[key] = {"receiver": self.ids[name], "directions": view["selected"],
                                "handoff": "接受方案约束重新核验", "continuing": name == "design"}
        return {"plan": plan, "assignments": assignments, "decisions": {k: "建议试验" for k in view["selected"]},
                "expected_gain": "减少重复输入", "experiment": "离线回放", "risks": ["版本滞后"],
                "ask": "是否批准这次试点", "evidence": ["brief"]}

    def review_plan(self, **changes):
        work = self.book("REVIEW_PLAN", "judge")
        return self.finish(work, {"proposal": work["context"]["proposal"], "verdict": "ACCEPT",
                                  "originals_verified": True, "boundary_verified": True, "budget_verified": True,
                                  "evidence": ["brief"], "reason": "证据完整", **changes})

    def approved(self, **config):
        self.do("PROPOSE", self.proposal(**config))
        result = self.review_plan()
        assert result["accepted"], result
        digest = self.view()["decision"]
        self.run("approve", decision=digest)
        return digest

    def activate(self, **config):
        return self.run("activate", decision=self.approved(**config))
