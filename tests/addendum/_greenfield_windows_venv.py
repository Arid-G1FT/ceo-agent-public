"""Windows CI-only subprocess for first-party launch interop, no model, grants or signed decisions."""
import json, os, socket, sys
from contextlib import ExitStack
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from scripts import dsh_greenfield_source as source
from services.control_plane import owner_return, owner_runtime

if __name__=="__main__":
    recipe=json.loads(sys.stdin.readline())
    spec=source.venv_spec(recipe["installation"])
    base=Path(sys._base_executable).resolve(strict=True)
    assert spec.base==base
    owner_runtime._root=lambda:Path(os.environ["CEO_GREENFIELD_TEST_REGISTRY"])
    # Hosted runners need not have an interactive desktop. Use real file ownership
    # without claiming that this headless test authenticated a human.
    native_owner=owner_return.windows_interactive_file_owner
    owner_return.windows_interactive_file_owner=lambda path,**_:native_owner(path,interactive=False)
    with ExitStack() as stack:
        ports=[]
        for _ in range(2):
            sock=stack.enter_context(socket.socket())
            sock.bind(("127.0.0.1",0));sock.listen(2);ports.append(sock.getsockname()[1])
        pub=stack.enter_context(owner_runtime.retained_publication())
        print(json.dumps(dict(epoch=recipe["epoch"],runtime_key=pub.item.instance,ports=ports)),flush=True)
        sys.stdin.buffer.read(1)
