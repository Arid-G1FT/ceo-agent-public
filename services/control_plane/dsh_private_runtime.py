"""Private local Alpha service composition. Not an RPC endpoint or paid model dispatcher."""
import asyncio
import threading
from dataclasses import dataclass

from .dsh_native_team import ClosedDshSeat, DshProjectClient


@dataclass
class ProjectRuntime:
    bank: DshProjectClient
    sessions: tuple[str, ...]
    _loop: asyncio.AbstractEventLoop
    _thread: threading.Thread

    def close(self):
        if self._thread is threading.current_thread():
            raise RuntimeError("close this private runtime from the owning service thread")
        if not self._thread.is_alive():
            return
        try:
            self.bank.close()
        finally:
            self._loop.call_soon_threadsafe(self._loop.stop)
            self._thread.join(timeout=25)
            if self._thread.is_alive():
                raise RuntimeError("private DSH service thread did not shut down")


def open_project_runtime(pid, seat_params):
    """On the synchronous operator service thread: launch only, no calls to a model.

    Provide one installer-owned dictionary per ordered seat, with 'install' and the strict
    keyword-only fields accepted by ClosedDshSeat.open_checked. Do not expose this factory
    to HTTP, MCP, a model, or values loaded from project/task or conversation content.
    """
    if not isinstance(seat_params,(tuple,list)) or not 3 <= len(seat_params) <= 24:
        raise ValueError("expected separate planned lead/worker/reviewer seats")
    loop = asyncio.new_event_loop()
    alive = threading.Event()
    def run():
        asyncio.set_event_loop(loop)
        loop.call_soon(alive.set)
        try:
            loop.run_forever()
        finally:
            loop.close()
    thread = threading.Thread(target=run,name="private-dsh-sdk",daemon=True)
    thread.start()
    alive.wait()
    async def launch():
        seats = []
        try:
            for settings in seat_params:
                seats.append(await ClosedDshSeat.open_checked(**settings))
            bank = DshProjectClient(pid,seats,loop)
            return ProjectRuntime(bank,tuple(s.session_id for s in seats),loop,thread)
        except BaseException:
            await asyncio.gather(*(s.close() for s in seats),return_exceptions=True)
            raise
    try:
        return asyncio.run_coroutine_threadsafe(launch(),loop).result()
    except BaseException:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=25)
        raise
