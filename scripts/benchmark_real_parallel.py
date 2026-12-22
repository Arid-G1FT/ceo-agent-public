import hashlib
import json
import os
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
BASE = os.environ.get("CEO_AGENT_API", "http://127.0.0.1:8000")


def request(method, path, body=None):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        BASE + path, data=data, method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=150) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        raise RuntimeError(f"{method} {path}: {error.code} {error.read().decode('utf-8')}") from error


def milliseconds(start, end):
    return round((datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds() * 1000, 3)


def main():
    benchmark_started = time.perf_counter()
    repairs = []

    def ensure_valid(attempt):
        while attempt["receipt_status"] in ("INVALID", "QUARANTINED") and attempt["receipt_repair_round"] < 2:
            attempt = request("POST", f"/api/v1/attempts/{attempt['attempt_id']}/repair", {})
            repairs.append(attempt)
        if attempt["receipt_status"] != "VALID":
            raise RuntimeError(f"invalid receipt after repair: {attempt['attempt_id']} {attempt['validation_errors']}")
        return attempt

    resumed_project_id = os.environ.get("CEO_AGENT_BENCHMARK_PROJECT")
    if resumed_project_id:
        project_id = resumed_project_id
        initial_audit = request("GET", f"/api/v1/projects/{project_id}/audit/export")
        root_task_ids = {item["task_id"] for item in initial_audit["tasks"] if not item["dependencies"]}
        parallel_attempts = [
            ensure_valid(item) for item in initial_audit["attempts"] if item["task_id"] in root_task_ids
        ]
        parallel = {"attempts": parallel_attempts, "errors": [], "recovered": True}
    else:
        project = request("POST", "/api/v1/projects", {
            "title": "真实多 Agent 并行基准：咖啡店开业推广",
            "goal": "由两个独立研究角色并行产出假设性简报，再由汇总角色整合为开业推广草案。",
            "constraints": ["不使用网络或工具", "所有市场判断均为未经验证的假设", "仅生成中文文本"],
            "expected_deliverables": ["两路研究简报", "一份整合推广草案", "独立 AI 评审记录"],
        })
        project_id = project["project_id"]
        request("POST", f"/api/v1/projects/{project_id}/plan", {
            "complex": True,
            "tasks": [
                {"title": "目标用户研究", "description": "为假想社区咖啡店提出两个人群假设及其需求；不超过120字，明确是未经验证的假设。"},
                {"title": "开业渠道研究", "description": "为假想社区咖啡店提出两个低成本开业渠道及理由；不超过120字，不访问网络。"},
                {"title": "整合开业简报", "description": "综合两个上游交付物，形成不超过180字的开业推广草案；保留假设边界，不添加虚构事实。", "dependencies": [0, 1]},
            ],
        })
        endpoint = f"/api/v1/projects/{project_id}/attempts:run-ready"
        parallel = request("POST", endpoint, {"provider": "kimi"})
        if parallel["errors"] or len(parallel["attempts"]) != 2:
            raise RuntimeError("parallel stage failed: " + json.dumps(parallel, ensure_ascii=False))
        parallel["attempts"] = [ensure_valid(item) for item in parallel["attempts"]]

    endpoint = f"/api/v1/projects/{project_id}/attempts:run-ready"
    reviews = []
    for attempt in parallel["attempts"]:
        current = request("GET", f"/api/v1/attempts/{attempt['attempt_id']}")
        if current["review_id"]:
            continue
        if current["evidence_ids"]:
            evidence = {"evidence_id": current["evidence_ids"][-1], "reused": True}
        else:
            evidence = request("POST", f"/api/v1/attempts/{attempt['attempt_id']}/evidence", {
                "artifact_id": attempt["artifact_ids"][-1],
                "statement": "本地产物 SHA-256 与来源 Attempt 已绑定；内容质量交由独立 Kimi 评审；未经人工抽验。",
            })
        review = request("POST", f"/api/v1/attempts/{attempt['attempt_id']}/reviews/auto", {})
        reviews.append({"evidence": evidence, "review": review})

    latest_join = None
    if resumed_project_id:
        join_task = next(
            item for item in request("GET", f"/api/v1/projects/{project_id}/tasks") if item["dependencies"]
        )
        if join_task["attempt_ids"]:
            latest_join = request("GET", f"/api/v1/attempts/{join_task['attempt_ids'][-1]}")
    if latest_join and latest_join["status"] == "FAILED":
        started = time.perf_counter()
        retry = request("POST", f"/api/v1/tasks/{join_task['task_id']}/attempts", {"provider": "kimi"})
        joined = {
            "attempts": [retry], "errors": [], "retried_after_process_failure": True,
            "wall_ms": round((time.perf_counter() - started) * 1000, 3),
        }
    else:
        joined = request("POST", endpoint, {"provider": "kimi"})
    if joined["errors"] or len(joined["attempts"]) != 1:
        raise RuntimeError("join stage failed: " + json.dumps(joined, ensure_ascii=False))
    final_attempt = ensure_valid(joined["attempts"][0])
    joined["attempts"] = [final_attempt]
    final_evidence = request("POST", f"/api/v1/attempts/{final_attempt['attempt_id']}/evidence", {
        "artifact_id": final_attempt["artifact_ids"][-1],
        "statement": "汇总产物 SHA-256、两个上游依赖及来源 Attempt 已绑定；未经人工抽验。",
    })
    final_review = request("POST", f"/api/v1/attempts/{final_attempt['attempt_id']}/reviews/auto", {})
    reviews.append({"evidence": final_evidence, "review": final_review})

    audit = request("GET", f"/api/v1/projects/{project_id}/audit/export")
    artifact_checks = []
    for artifact in audit["artifacts"]:
        path = Path(artifact["storage_path"])
        actual = hashlib.sha256(path.read_bytes()).hexdigest()
        artifact_checks.append({
            "artifact_id": artifact["artifact_id"], "sha256": artifact["sha256"],
            "actual_sha256": actual, "matches": actual == artifact["sha256"],
            "content": path.read_text(encoding="utf-8"),
        })
    if not all(item["matches"] for item in artifact_checks):
        raise RuntimeError("artifact hash verification failed")

    attempts = parallel["attempts"] + joined["attempts"]
    roots = parallel["attempts"]
    completions = {}
    for event in audit["events"]:
        if event["event_type"] == "ATTEMPT_COMPLETED":
            completions.setdefault(event["payload"]["attempt_id"], event["created_at"])
    durations = {
        item["attempt_id"]: milliseconds(item["created_at"], completions[item["attempt_id"]]) for item in attempts
    }
    parallel_wall = milliseconds(
        min(item["created_at"] for item in roots),
        max(completions[item["attempt_id"]] for item in roots),
    )
    overlap = max(0, milliseconds(
        max(item["created_at"] for item in roots),
        min(completions[item["attempt_id"]] for item in roots),
    ))
    sequential_sum = sum(durations[item["attempt_id"]] for item in roots)
    provider_status = request("GET", "/api/v1/provider/status")
    result = {
        "schema_version": "ceo-agent-real-parallel-benchmark/v1",
        "project_id": project_id, "provider": "kimi", "model": "kimi-code/k3",
        "simulated_only": False, "review_note": "AI_REVIEWED；未经人工抽验",
        "budget": {
            "max_requests": provider_status["max_real_requests"],
            "max_tokens": provider_status["max_total_tokens"], "cash_cost_cny": 0,
        },
        "performance": {
            "parallel_stage_wall_ms": parallel_wall,
            "parallel_stage_server_sum_ms": round(sequential_sum, 3),
            "parallel_overlap_ms": round(overlap, 3),
            "parallel_speedup_vs_sequential_sum": round(sequential_sum / parallel_wall, 3),
            "join_stage_wall_ms": joined["wall_ms"],
            "script_wall_ms": round((time.perf_counter() - benchmark_started) * 1000, 3),
            "attempt_durations_ms": durations,
        },
        "session_ids": {item["attempt_id"]: item["session_id"] for item in attempts},
        "receipt_statuses": {item["attempt_id"]: item["receipt_status"] for item in attempts},
        "task_statuses": {item["task_id"]: item["status"] for item in audit["tasks"]},
        "real_provider_requests": audit["real_provider_requests"],
        "real_provider_tokens": audit["real_provider_tokens"],
        "artifact_checks": artifact_checks, "repairs": repairs,
        "parallel_response": parallel, "join_response": joined,
        "reviews": reviews, "audit": audit,
    }
    output = ROOT / "evidence" / f"real-parallel-benchmark-{project_id}.json"
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (ROOT / "evidence" / "real-parallel-benchmark-latest.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )
    print(json.dumps({key: value for key, value in result.items() if key not in ("audit", "reviews", "parallel_response", "join_response")}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
