"""One fixed host HTTPS request in a disposable, deadline-bound process.

This stdlib-only file is also the isolated child entry. No credentials are
loaded here: the explicitly authorized host caller supplies the key in memory.
"""
from base64 import b64decode, b64encode
from dataclasses import dataclass
from http.client import HTTPSConnection
import json
import math
import os
from pathlib import Path
import ssl
import subprocess
import sys
from time import monotonic


MAX_RESPONSE = 65536
MAX_BODY = 12288
MAX_REPORT_BODY = 24576
# Base64 body plus bounded key, deadline and fixed envelope fields.
MAX_REQUEST_ENVELOPE = 4 * ((MAX_REPORT_BODY + 2) // 3) + 2 * 512 + 256
MAX_ENVELOPE = 90000


class ProviderHTTPError(RuntimeError):
    pass


@dataclass(frozen=True)
class HTTPResponse:
    status_code: int
    body: bytes


def _remaining(deadline):
    if not isinstance(deadline, (int, float)) or not math.isfinite(deadline):
        raise ProviderHTTPError("Invalid provider deadline")
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise ProviderHTTPError("Provider deadline expired")
    return min(remaining, 25)


def _key(api_key):
    if (not isinstance(api_key, str) or not 1 <= len(api_key) <= 512
            or any(not 33 <= ord(char) <= 126 for char in api_key)):
        raise ProviderHTTPError("Invalid provider request")


def _input(body, api_key, *, report=False):
    if type(report) is not bool:
        raise ProviderHTTPError("Invalid provider request mode")
    limit = MAX_REPORT_BODY if report else MAX_BODY
    if type(body) is not bytes or not 0 < len(body) <= limit:
        raise ProviderHTTPError("Invalid provider request")
    _key(api_key)


def _object(raw):
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError
        return result

    def finite(_):
        raise ValueError

    return json.loads(raw, object_pairs_hook=unique, parse_constant=finite)


def send_https(body, api_key, *, deadline, report=False):
    """Child-only network entry. Redirects, proxies and retries are absent."""
    _input(body, api_key, report=report)
    connection = HTTPSConnection("api.deepseek.com", timeout=_remaining(deadline),
                                 context=ssl.create_default_context())
    try:
        connection.request("POST", "/chat/completions", body=body, headers={
            "Authorization": "Bearer " + api_key, "Content-Type": "application/json",
            "Accept": "application/json", "Accept-Encoding": "identity",
        })
        response = connection.getresponse()
        content_type = response.getheader("Content-Type", "").split(";", 1)[0].strip().lower()
        if (content_type != "application/json"
                or response.getheader("Content-Encoding", "identity").lower() != "identity"):
            raise ProviderHTTPError("Invalid provider response type")
        output = bytearray()
        while True:
            remaining = _remaining(deadline)
            # Parent process timeout also covers DNS/TLS/headers and slow reads.
            if getattr(connection, "sock", None) is not None:
                connection.sock.settimeout(remaining)
            chunk = response.read1(min(4096, MAX_RESPONSE + 1 - len(output)))
            if not chunk:
                break
            output.extend(chunk)
            if len(output) > MAX_RESPONSE:
                raise ProviderHTTPError("Provider response exceeds limit")
        _remaining(deadline)
        return HTTPResponse(response.status, bytes(output))
    except Exception:
        raise ProviderHTTPError("Provider HTTPS request failed") from None
    finally:
        connection.close()


class FixedHTTPSender:
    """Callable supplied explicitly to HostTextBroker; never an implicit fallback."""

    def __init__(self, api_key, *, report=False):
        _key(api_key)
        if type(report) is not bool:
            raise ProviderHTTPError("Invalid provider request mode")
        self._api_key = api_key
        self._report = report

    def __call__(self, body, *, deadline):
        _input(body, self._api_key, report=self._report)
        deadline = min(deadline, monotonic() + 25)
        timeout = _remaining(deadline)
        request = {"api_key": self._api_key, "body_base64": b64encode(body).decode("ascii"),
                   "deadline": deadline}
        if self._report:
            request["report"] = True
        envelope = json.dumps(request, separators=(",", ":")).encode("utf-8")
        try:
            # run kills and waits for its one child on TimeoutExpired. The child
            # has no process-spawning code and emits at most one bounded record.
            result = subprocess.run(
                [sys.executable, "-I", str(Path(__file__).resolve())], input=envelope,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, shell=False,
                env={"SystemRoot": os.environ.get("SystemRoot", r"C:\Windows")},
                timeout=timeout, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            _remaining(deadline)
            if result.returncode != 0 or result.stderr or len(result.stdout) > MAX_ENVELOPE:
                raise ValueError
            value = _object(result.stdout)
            if (not isinstance(value, dict) or set(value) != {"status_code", "body_base64"}
                    or type(value["status_code"]) is not int or not 100 <= value["status_code"] <= 599
                    or not isinstance(value["body_base64"], str)):
                raise ValueError
            payload = b64decode(value["body_base64"], validate=True)
            if len(payload) > MAX_RESPONSE:
                raise ValueError
            from .provider_broker import ProviderResponse

            return ProviderResponse(value["status_code"], payload)
        except Exception:
            raise ProviderHTTPError("Provider request failed or its outcome is unknown") from None


def _main():
    try:
        raw = sys.stdin.buffer.read(MAX_REQUEST_ENVELOPE + 1)
        if len(raw) > MAX_REQUEST_ENVELOPE:
            raise ValueError
        value = _object(raw)
        if not isinstance(value, dict):
            raise ValueError
        fields = {"api_key", "body_base64", "deadline"}
        if set(value) == fields:
            mode = {}
        elif set(value) == fields | {"report"} and value["report"] is True:
            mode = {"report": True}
        else:
            raise ValueError
        deadline = value["deadline"]
        if type(deadline) not in (int, float) or not math.isfinite(deadline) or deadline - monotonic() > 25:
            raise ValueError
        _remaining(deadline)
        response = send_https(b64decode(value["body_base64"], validate=True), value["api_key"],
                              deadline=deadline, **mode)
        print(json.dumps({"status_code": response.status_code,
                          "body_base64": b64encode(response.body).decode("ascii")}, separators=(",", ":")))
    except Exception:
        # Never let an HTTP/TLS/JSON exception include key, headers or raw body.
        sys.stderr.write("Provider child request failed\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
