"""Replace a quiescent paired service under the original, still-running desktop.

Only the anonymous child pipes carry the resume handle. It never comes from the
root stream, a URL, an environment variable, a database or a command-line flag.
"""
from contextlib import contextmanager
import json
import multiprocessing
from threading import Thread
from time import monotonic, sleep

from services.control_plane.native_broker import Link, receive, send

UNAVAILABLE = {"error": 503, "reason": "workbench port pair not ready"}


@contextmanager
def _child(bank, target, args, checkpoint):
    context = multiprocessing.get_context("spawn")
    root, channel = context.Pipe()
    parent, native = context.Pipe()
    worker = context.Process(target=target, args=(*args, (channel, native, checkpoint)))
    worker.start()
    native.close()
    channel.close()
    server = Thread(target=bank.listen, args=(parent,), daemon=True)
    server.start()
    try:
        status = receive(root)
        if not isinstance(status, dict) or set(status) != {"ready"} or type(status["ready"]) is not bool:
            raise RuntimeError("service startup did not complete")
        yield worker, root, status["ready"]
    finally:
        root.close()
        # EOF detaches this desktop but leaves the HTTP workbench available.
        worker.join()
        server.join()
        if worker.exitcode:
            raise RuntimeError("service stopped unexpectedly")


def _emit(sink, message):
    sink.write(json.dumps(message, ensure_ascii=False).encode() + b"\n")
    sink.flush()


def supervise(bank, target, args, source, sink):
    checkpoint = previous = None
    try:
        while True:
            with _child(bank, target, args, checkpoint) as (worker, root, ready):
                if checkpoint:
                    _emit(sink, {"result": {"status": "RESTARTED", "before": previous, "after": worker.pid}}
                          if ready else UNAVAILABLE)
                for line in source:
                    if len(line) > 256000:
                        _emit(sink, {"error": 413, "reason": "input too large"})
                        continue
                    send(root, line.decode("utf-8", "replace"))
                    response = receive(root)
                    if response.keys() == {"_replace"}:
                        previous, checkpoint = worker.pid, response["_replace"]
                        break
                    _emit(sink, response)
                else:
                    return
    finally:
        bank.close()


def attach(team, managed):
    from services.control_plane import native_checkpoint
    from services.control_plane.store import Store
    channel, pipe, snapshot = managed
    team.broker = Link(pipe)
    if snapshot:
        snap, ref = snapshot
        team._require_profile()
        native_checkpoint.restore(Store(), team, team.broker.resume(ref), snap)


def coordinate(team, managed, server, pair_ready):
    from services.control_plane import native_checkpoint, native_planning, native_run
    from services.control_plane.planning import require
    from services.control_plane.store import Store

    def restart():
        require(team.client and not team.login and not team.closed, "live private team required", 403)
        team._require_profile()
        snapshot = native_checkpoint.capture(Store(), team)
        ref = team.client.ref
        # No further native operation may enter during the old HTTP service's shutdown.
        team.closed, team.client = True, None
        server.should_exit = True
        return {"_replace": [snapshot, ref]}

    command, pipe, _ = managed
    with command, pipe:
        try:
            while not server.started and not server.should_exit:
                sleep(0.02)
            if not server.started:
                return
            ready = pair_ready()
            if ready:
                team.driver = native_run.Driver(team)
                if managed[2]:
                    team.driver.restore(Store())
            send(command, {"ready": ready})
            due = None
            while not server.should_exit:
                if ready and team.driver.run_id:
                    # A board read must not restart the entire delay. A queued control or EOF wins a tie.
                    current = monotonic()
                    if due is None:
                        due = current + team.driver.delay
                    if not command.poll(max(0, due - current)):
                        if not server.should_exit:
                            team.driver.tick()
                        due = None
                        continue
                line = receive(command).encode()
                if not ready:
                    # Preserve the private connection for a controlled retry, without
                    # allowing work to advance under an unverified HTTP service.
                    try:
                        retry = json.loads(line) == {"op": "restart"}
                    except ValueError:
                        retry = False
                    if not retry:
                        send(command, UNAVAILABLE)
                        continue
                response = native_planning.respond(team, line, restart=restart)
                send(command, response)
                if "_replace" in response:
                    return
        except (EOFError, OSError):
            return
        finally:
            team.close()
