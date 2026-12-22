import hashlib
import json
from pathlib import PurePosixPath

from packages.contracts.schemas import now


class DomainError(ValueError):
    pass


def validate_dag(tasks, nodes=None):
    if nodes is not None:
        owners = [node.accountable_owner for node in nodes]
        if len(owners) != len(set(owners)):
            raise DomainError("each node requires a unique accountable owner")
    ids = {task.task_id for task in tasks}
    visiting, visited = set(), set()

    def visit(task_id):
        if task_id in visiting:
            raise DomainError("DAG cycle detected")
        if task_id in visited:
            return
        visiting.add(task_id)
        task = next(task for task in tasks if task.task_id == task_id)
        for dependency in task.dependencies:
            if dependency not in ids:
                raise DomainError("unknown dependency")
            visit(dependency)
        visiting.remove(task_id)
        visited.add(task_id)

    for task in tasks:
        visit(task.task_id)


def join_ready(task, tasks):
    by_id = {item.task_id: item for item in tasks}
    return all(by_id[dependency].status == "DONE" for dependency in task.dependencies)


def params_hash(params):
    return hashlib.sha256(json.dumps(params, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def authorize(grant, capability, resource_path, contract_version, params):
    if grant is None:
        raise DomainError("permission denied: grant required")
    if grant.status != "ACTIVE" or grant.expires_at <= now():
        raise DomainError("permission denied: grant inactive or expired")
    if grant.capability != capability:
        raise DomainError("capability mismatch")
    path = PurePosixPath(resource_path)
    root = PurePosixPath(grant.resource_path)
    if path.is_absolute() or ".." in path.parts or root.is_absolute() or ".." in root.parts:
        raise DomainError("path traversal or absolute path rejected")
    if path != root and root not in path.parents:
        raise DomainError("resource scope exceeded")
    if grant.contract_version != contract_version:
        raise DomainError("contract version mismatch")
    if grant.params_hash != params_hash(params):
        raise DomainError("parameter hash mismatch")
    return True
