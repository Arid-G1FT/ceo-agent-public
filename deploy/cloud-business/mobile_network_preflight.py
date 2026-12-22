"""Check two public HTTPS endpoints without starting or authenticating a Tailscale node."""
from datetime import datetime, timezone
from http.client import HTTPException, HTTPSConnection
import json
import re
import socket
import ssl


CONTROL = "controlplane.tailscale.com"
MAP_PATH = "/derpmap/default"


def https_get(host, path, limit):
    # Direct TLS with stdlib hostname verification, no redirects, proxies, or account headers.
    client = HTTPSConnection(host, 443, timeout=3)
    try:
        client.request("GET", path, headers={"User-Agent": "ceo-agent-mobile-preflight/1"})
        response = client.getresponse()
        data = response.read(limit + 1)
        if len(data) > limit:
            raise ValueError("response_too_large")
        return response.status, data
    finally:
        client.close()


def observe(get, host, path, limit):
    observation = {"host": host}
    try:
        status, data = get(host, path, limit)
        observation.update(http_status=status, state="reachable" if 200 <= status < 300 else "http_error")
        return observation, data
    except TimeoutError:
        observation["state"] = "timeout"
    except socket.gaierror:
        observation["state"] = "dns_error"
    except ssl.SSLError:
        observation["state"] = "tls_error"
    except (OSError, HTTPException):
        observation["state"] = "connection_error"
    except ValueError:
        observation["state"] = "response_too_large"
    return observation, b""


def first_relay(payload):
    directory = json.loads(payload)
    regions = directory.get("Regions") if isinstance(directory, dict) else None
    if isinstance(regions, dict):
        for region in regions.values():
            nodes = region.get("Nodes") if isinstance(region, dict) else None
            if not isinstance(nodes, list):
                continue
            for node in nodes:
                if not isinstance(node, dict) or node.get("STUNOnly") or node.get("DERPPort", 0) not in (0, 443):
                    continue
                host = node.get("HostName")
                if isinstance(host, str) and re.fullmatch(r"derp[0-9]+[a-z]*\.tailscale\.com", host):
                    return host
    raise ValueError("no_official_derp_443")


def probe(get=https_get):
    control, body = observe(get, CONTROL, MAP_PATH, 256 * 1024)
    relay = {"state": "not_attempted"}
    if control["state"] == "reachable":
        try:
            host = first_relay(body)
        except (ValueError, RecursionError):
            control["directory"] = "invalid_or_no_official_relay"
        else:
            control["directory"] = "official_relay_found"
            relay, _ = observe(get, host, "/derp/probe", 4096)
    return {"checked_at": datetime.now(timezone.utc).isoformat(), "control": control, "derp": relay,
            "basic_https": relay["state"] == "reachable", "tailnet_authenticated": False,
            "phone_path_verified": False, "review_note": "未经人工抽验"}


if __name__ == "__main__":
    report = probe()
    print(json.dumps(report, ensure_ascii=False), flush=True)
    raise SystemExit(0 if report["basic_https"] else 1)
