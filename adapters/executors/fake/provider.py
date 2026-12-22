from packages.contracts.schemas import new_id, now


def execute(task):
    """Return a deterministic local receipt; never invokes a real provider."""
    receipt = {
        "receipt_id": new_id(),
        "provider": "fake",
        "model": "fake-v1",
        "session_id": f"fake-{new_id()}",
        "task_id": task["task_id"],
        "status": "COMPLETED",
        "output": f"SIMULATED ONLY\nTask: {task['title']}\n{task['description']}\n",
        "usage": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
        "simulated_only": True,
        "created_at": now().isoformat(),
    }
    return receipt
