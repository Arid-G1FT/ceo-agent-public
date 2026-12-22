"""Send at most one synthetic handset notification using the validation volume."""
import json
import os
import re
import sys
from pathlib import Path


TEST_CODE = "CEO-1118-01"


def send_once(directory, publish):
    if not os.environ.get("CEO_AGENT_NTFY_TOPIC", "").strip():
        return {"status": "UNCONFIGURED"}
    claim = directory / f"{TEST_CODE}.claim"
    receipt = directory / f"{TEST_CODE}.json"
    unknown = {"status": "UNKNOWN", "test_code": TEST_CODE}
    try:
        with claim.open("x") as marker:
            marker.write(TEST_CODE)
            marker.flush()
            os.fsync(marker.fileno())
    except FileExistsError:
        return json.loads(receipt.read_text()) if receipt.exists() else unknown
    if os.name == "posix":
        # Persist the newly created name before allowing a network side effect.
        for path in (directory.parent, directory):
            descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)

    # A crash after this point can follow a successful send. Keep the claim on every path.
    result = unknown
    try:
        reply = publish("CEO Agent cloud test", f"CEO Agent 手机验收 {TEST_CODE}。这是一条合成测试通知。")
        if reply.get("status") == "sent" and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", str(reply.get("id") or "")):
            result = {"status": "CHANNEL_ACCEPTED", "message_id": reply["id"],
                      "handset": "AWAITING_CONFIRMATION", "test_code": TEST_CODE}
    except (OSError, ValueError):
        pass
    pending = receipt.with_suffix(".pending")
    with pending.open("x") as out:
        json.dump(result, out)
        out.flush()
        os.fsync(out.fileno())
    pending.replace(receipt)
    return result


def main():
    if (os.environ.get("RAILWAY_ENVIRONMENT_ID") != "00000000-0000-4000-8000-000000000002"
            or os.environ.get("RAILWAY_SERVICE_ID") != "00000000-0000-4000-8000-000000000016"):
        raise SystemExit("expected the isolated validation service")
    volume = Path("/var/lib/ceo-validation")
    if not volume.is_mount():
        raise SystemExit("persistent volume required for send-once claim")
    directory = volume / "handset-verification"
    directory.mkdir(exist_ok=True)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from adapters.notifications.ntfy import publish

    result = send_once(directory, publish)
    print("CEO_HANDSET " + json.dumps(result, ensure_ascii=True))
    return 0 if result["status"] == "CHANNEL_ACCEPTED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
