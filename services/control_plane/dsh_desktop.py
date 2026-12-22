"""Run the DSH desktop Kernel on loopback, using its own persistent store."""
import os
import socket
from pathlib import Path


def main():
    # Reserve the expected address before opening or altering any state.
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 8000))
        root = Path(__file__).resolve().parents[2]
        state = root / "data" / "dsh-desktop-kernel"
        os.environ.update(CEO_AGENT_DB=str(state / "kernel.sqlite3"),
                          CEO_AGENT_DB_BACKEND="sqlite",
                          CEO_AGENT_ARTIFACTS=str(state / "artifacts"),
                          CEO_AGENT_LEDGER=str(state / "provider-ledger.json"))
        os.environ.pop("CEO_AGENT_DB_EXISTING_ONLY", None)
        from services.control_plane.store import Store
        db = Store()
        with db.transaction():
            if not db.list("settings", "setting_id", "execution"):
                db.insert("settings", {"setting_id": "execution", "enabled": False,
                                       "reason": "Initial local setup; owner kickoff approval required"})
        from services.control_plane.main import create_app
        from uvicorn import Config, Server
        Server(Config(create_app(), access_log=False)).run(sockets=[listener])


if __name__ == "__main__":
    main()
