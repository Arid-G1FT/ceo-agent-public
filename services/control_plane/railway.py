"""Authenticated entry point for the Railway control plane."""
import hashlib
import hmac
import logging
import os
from pathlib import Path
import re

from fastapi import Request
from fastapi.responses import JSONResponse

from services.control_plane.main import create_app
from services.control_plane.store import Store


audit = logging.getLogger("ceo.cloud.access")
# The public interface admits owner commands. Worker commands use the private
# OperatorChannel, where a trusted launcher supplies the scope and the fence.
OWNER_WRITES = re.compile(
    r"/api/v2/coordinator/(?:sessions|threads|messages(?:/[^/]+/respond)?|profile|memories|triggers|watchdog)"
    r"|/api/v2/host/projects/[^/]+/plan"
    r"|/api/v1/(?:projects(?:/[^/]+/(?:pause|resume))?|decisions(?:/[^/]+/(?:approve|reject))?)"
)


def create_cloud_app():
    digest = os.environ.get("CEO_AGENT_ADMIN_KEY_SHA256", "")
    if not re.fullmatch("[a-f0-9]{64}", digest):
        raise RuntimeError("Configure a valid CEO_AGENT_ADMIN_KEY_SHA256 before starting")
    if os.environ.get("RAILWAY_ENVIRONMENT_ID"):
        if os.environ.get("RAILWAY_VOLUME_MOUNT_PATH") != "/data" or not Path("/data").is_mount():
            raise RuntimeError("A persistent Railway volume mounted at /data is required")

    from services.control_plane.cloud_dashboard import ORIGIN
    configured = os.environ.get("CEO_AGENT_DASHBOARD_ORIGIN", "")
    if configured and (not re.fullmatch(r"https://[a-z0-9.-]+", configured) or configured.endswith(".invalid")):
        raise RuntimeError("Configure a real, bare HTTPS CEO_AGENT_DASHBOARD_ORIGIN")
    if os.environ.get("RAILWAY_ENVIRONMENT_ID") and not configured:
        raise RuntimeError("Cloud deployment requires explicit CEO_AGENT_DASHBOARD_ORIGIN")
    origin = configured or ORIGIN

    db = Store()
    with db.transaction():
        if not db.list("settings", "setting_id", "execution"):
            db.insert("settings", {"setting_id": "execution", "enabled": False,
                                   "reason": "Cloud initialization; owner approval required"})

    logging.basicConfig(level=logging.INFO)
    def owner_valid(request):
        values = request.headers.getlist("authorization")
        if len(values) != 1 or not values[0].startswith("Bearer "):
            return False
        key = values[0][7:]
        return bool(key) and hmac.compare_digest(hashlib.sha256(key.encode()).hexdigest(), digest)

    # Local fixture servers may use a loopback origin for browser acceptance.
    local = os.environ.get("CEO_AGENT_DASHBOARD_TEST_ORIGIN", "")
    if not configured and not os.environ.get("RAILWAY_ENVIRONMENT_ID") and re.fullmatch(r"http://127\.0\.0\.1:[0-9]{1,5}", local):
        origin = local
    application = create_app(dashboard_owner=owner_valid, dashboard_origin=origin)

    @application.middleware("http")
    async def owner_access(request: Request, call_next):
        method, path = request.method, request.url.path
        if method == "GET" and path == "/health":
            return await call_next(request)
        if path == "/dashboard" or path.startswith("/dashboard/"):
            if method == "POST":
                length = request.headers.get("content-length", "")
                if not length.isascii() or not length.isdigit() or len(length) > 4 or int(length) > 4096:
                    return JSONResponse({"detail": "Invalid request size"}, 413)
            response = await call_next(request)
            response.headers["Cache-Control"] = "no-store"
            response.headers["Referrer-Policy"] = "no-referrer"
            response.headers["Content-Security-Policy"] = ("default-src 'none'; script-src 'self'; "
                "connect-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                "font-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
            return response
        if not owner_valid(request):
            audit.info("unauthenticated")
            return JSONResponse({"detail": "Authentication required"}, 401,
                                headers={"WWW-Authenticate": "Bearer", "Cache-Control": "no-store"})
        if method not in ("GET", "HEAD") and not (
            method in ("POST", "PATCH") and OWNER_WRITES.fullmatch(path)
        ):
            audit.info("scope_required")
            return JSONResponse({"detail": "Operation not admitted on the owner interface"}, 403,
                                headers={"Cache-Control": "no-store"})
        response = await call_next(request)
        route = request.scope.get("route")
        audit.info("authorized %s %s %s", method, getattr(route, "path", "unmatched"), response.status_code)
        response.headers["Cache-Control"] = "no-store"
        return response

    return application
