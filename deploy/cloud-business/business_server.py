"""Isolated project and task validation on the control plane's PostgreSQL store."""
from contextlib import asynccontextmanager
import os
from pathlib import Path

import uvicorn

from services.control_plane.main import create_app
from services.control_plane.store import Store


ROUTES = {
    ("GET", "/health"),
    ("POST", "/api/v1/projects"),
    ("GET", "/api/v1/projects/{project_id}"),
    ("POST", "/api/v1/projects/{project_id}/plan"),
    ("GET", "/api/v1/projects/{project_id}/tasks"),
    ("GET", "/api/v1/tasks/{task_id}"),
}


def validate_storage():
    if os.environ.get("CEO_AGENT_DB_BACKEND") != "postgres":
        raise RuntimeError("cloud business validation requires CEO_AGENT_DB_BACKEND=postgres")
    try:
        store = Store()
        if getattr(store, "backend", None) != "postgres":
            raise RuntimeError()
        with store.connect() as connection:
            connection.execute("SELECT current_setting('server_version_num')").fetchone()
    except Exception:
        raise RuntimeError("postgres backend or connection is unavailable") from None


@asynccontextmanager
async def validation_lifespan(app):
    validate_storage()
    yield


def validation_app(web_dir=None):
    app = create_app(require_device_auth=True)
    app.router.routes[:] = [
        route for route in app.routes
        if route.methods and all((method, route.path) in ROUTES for method in route.methods)
    ]
    # Reuse the domain handlers and their device authentication. Validation does
    # not own background schedules or recovery of attempts from another worker.
    app.router.lifespan_context = validation_lifespan
    web = Path(__file__).resolve().parent / "web" if web_dir is None else Path(web_dir)
    if (web / "index.html").is_file():
        from services.control_plane.mobile import mount_mobile
        return mount_mobile(app, web, validation_lifespan)
    return app


if __name__ == "__main__":
    uvicorn.run(validation_app(), host="127.0.0.1", port=int(os.environ.get("PORT", "8080")),
                proxy_headers=False, access_log=False)
