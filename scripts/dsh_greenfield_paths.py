"""Dedicated first-run writable roots. The install, DPAPI registry and official credential resolver are not project data."""
import os, stat
from pathlib import Path

from services.control_plane.dsh_cold_scope import check, identity

DIRS=("workspaces","artifacts","backups","ledger","provider-output","kimi-home","temp","cwd")
VARS={"CEO_AGENT_WORKSPACES":"workspaces","CEO_AGENT_ARTIFACTS":"artifacts","CEO_AGENT_BACKUPS":"backups",
      "CEO_AGENT_LEDGER":"ledger/provider.json","CEO_AGENT_PROVIDER_OUTPUT":"provider-output",
      "CEO_AGENT_KIMI_HOME":"kimi-home","TMP":"temp","TEMP":"temp","TMPDIR":"temp"}


def dir_id(path):
    info=path.lstat()
    check(path.is_absolute() and path.resolve(strict=True)==path and stat.S_ISDIR(info.st_mode)
          and not (getattr(info,"st_file_attributes",0)&stat.FILE_ATTRIBUTE_REPARSE_POINT)
          and info.st_dev and info.st_ino,"not an original ordinary directory")
    return [info.st_dev,info.st_ino]


def values(db):
    root=db.parent/"runtime-data"
    return {k:str(root/v) for k,v in VARS.items()}


def capture(db):
    identity(db)
    root=db.parent/"runtime-data"
    paths=[db.parent,root,*[root/n for n in DIRS]]
    ids=[dir_id(p) for p in paths]
    check(all(i[0]==ids[0][0] for i in ids) and len(set(map(tuple,ids)))==len(ids),
          "aliased or foreign writable directory")
    for name in ("provider.json","provider.json.tmp","provider.json.lock"):
        ledger=root/"ledger"/name
        if os.path.lexists(ledger):
            check(identity(ledger)[0]==ids[0][0],"not an original provider ledger")
    return ids


def make(db):
    identity(db);root=db.parent/"runtime-data"
    # Never inspect or adopt an existing side tree. Refuse concurrent creators.
    root.mkdir(mode=0o700,exist_ok=False)
    dir_id(root)
    for n in DIRS:
        (root/n).mkdir(mode=0o700,exist_ok=False)
    ids=capture(db)
    check(all(not any((root/n).iterdir()) for n in DIRS),"new empty data directories required")
    return ids


def check_env(db,expected):
    root=db.parent/"runtime-data"
    check(values(db).items()<=os.environ.items() and Path.cwd()==root/"cwd" and capture(db)==expected,
          "wrong runtime paths, working directory or physical identity")
