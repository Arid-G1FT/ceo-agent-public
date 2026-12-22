"""Owner-operated restore from a verified Railway PostgreSQL backup into a new private local cluster."""
from contextlib import contextmanager
import csv
from datetime import UTC, datetime, timedelta
import hashlib
from http.client import HTTPConnection
from importlib.util import find_spec
import io
import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
import sysconfig
from tempfile import NamedTemporaryFile, TemporaryDirectory
from threading import Thread
import time
from urllib.request import urlopen
from uuid import UUID, uuid4
import webbrowser
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
DEST_SHA = "510e062a8535247affc36841541f30eb9cb361477fe8029fa52009737422a853"
FRESH_FETCH = "owner_downloaded_from_california_during_drill"
BUCKET_PAGE = ("https://railway.com/project/00000000-0000-4000-8000-000000000006/bucket/"
               "00000000-0000-4000-8000-000000000004?environmentId=00000000-0000-4000-8000-000000000002")
# Synthetic target binding; not evidence of a real backup or report. Replace only in an authorized deployment-specific copy.
EXPECTED = {"project_id":"00000000-0000-4000-8000-000000000009", "task_id":"00000000-0000-4000-8000-000000000001",
            "artifact_id":"00000000-0000-4000-8000-000000000005", "run_id":"00000000-0000-4000-8000-000000000015",
            "report_sha256":"6790070add61511142ca4706a849e08448bc1a2f7098d7e520ed0f9e60a3b528"}


def verified_receipt(row, deployment, recipient):
    capture = datetime.fromisoformat(row["snapshot_at"])
    digest = row["remote_sha256"]
    binding = row.get("binding", {})
    if (capture.utcoffset() != timedelta(0) or capture > datetime.now(UTC) or row["state"] != "verified"
            or row.get("business_backup") is False or row["deployment_id"] != str(UUID(deployment))
            or row.get("bucket_name_sha256", binding.get("bucket_name_sha256")) != DEST_SHA
            or binding.get("recipient_sha256") != hashlib.sha256(recipient.encode("ascii")).hexdigest()
            or not re.fullmatch("[a-f0-9]{64}", digest) or not re.fullmatch("[a-f0-9]{64}", row.get("release_sha256", ""))
            or row["key"] != f"ceo-pg/v1/{capture:%Y/%m/%d}/{digest}.age"
            or type(row["bytes"]) is not int or row["bytes"] <= 0):
        raise ValueError("快照没有匹配加州备份桶、机主公钥和云端业务回执。")
    result = {**{name:row[name] for name in ("key","state","deployment_id","bytes","snapshot_at","remote_sha256","release_sha256")},
              "bucket_name_sha256":DEST_SHA, "binding":{"recipient_sha256":binding["recipient_sha256"]}}
    cutoff = row.get("source_cutoff")
    if cutoff is not None:
        if (not isinstance(cutoff, dict) or set(cutoff) != {"snapshot_at","event_cursor","event_sha256"}
                or cutoff["snapshot_at"] != row["snapshot_at"] or type(cutoff["event_cursor"]) is not int
                or cutoff["event_cursor"] < 0 or (cutoff["event_cursor"] == 0 and cutoff["event_sha256"] is not None)
                or (cutoff["event_cursor"] > 0 and not re.fullmatch("[a-f0-9]{64}", str(cutoff["event_sha256"])))):
            raise ValueError("业务快照回执的截止事件字段不完整。")
        result["source_cutoff"] = dict(cutoff)
    return result


def recovery_targets(incident, elapsed_seconds, acquisition, receipt, restored):
    rpo = rto = None
    checked = restored.get("http_routes_verified") == 4 and restored.get("database_read_only") is True
    if checked and restored.get("fresh_runtime") and acquisition == FRESH_FETCH and elapsed_seconds >= 0:
        rto = elapsed_seconds
    cutoff = receipt.get("source_cutoff")
    if (checked and isinstance(cutoff, dict) and restored.get("source_cutoff_verified") is True
            and cutoff == restored.get("source_cutoff") and cutoff.get("snapshot_at") == restored.get("snapshot_at")
            and type(cutoff.get("event_cursor")) is int and cutoff["event_cursor"] > 0
            and re.fullmatch("[a-f0-9]{64}", str(cutoff.get("event_sha256")))):
        age = (incident-datetime.fromisoformat(cutoff["snapshot_at"])).total_seconds()
        if age >= 0:
            rpo = age
    def compare(actual, maximum):
        return "unverified" if actual is None else ("met" if actual <= maximum else "exceeded")
    return {"drill_rpo_seconds":rpo, "drill_rpo_limit_seconds":86400, "drill_rpo_target":compare(rpo,86400),
            "drill_rto_seconds":rto, "drill_rto_limit_seconds":14400, "drill_rto_target":compare(rto,14400),
            "actual_lost_business_records":None, "production_cutover_verified":False}


def cloud_receipt(recipient):
    from master_railway_validation import cli, TARGET
    rows = json.loads(cli("deployment", "list", *TARGET, "--limit", "25", "--json"))
    for deployment in rows:
        dep = str(UUID(deployment["id"]))
        if deployment.get("status") not in {"SUCCESS","REMOVED","CRASHED","SLEEPING"}:
            continue
        raw = cli("logs", dep, *TARGET, "--lines", "200", "--json", "--filter", "CEO_BACKUP")
        matches = []
        for line in raw.splitlines():
            text = json.loads(line).get("message", "")
            if text.startswith("CEO_BACKUP {"):
                item = json.loads(text[len("CEO_BACKUP "):])
                if item.get("state") == "verified":
                    try:
                        matches.append(verified_receipt(item, dep, recipient))
                    except (ValueError, KeyError, TypeError):
                        continue
        if matches:
            return max(matches, key=lambda r:datetime.fromisoformat(r["snapshot_at"]))
    raise ValueError("尚未找到机主公钥对应的真实云端业务备份回执。")


def available_receipt(recipient, cache, fetch=cloud_receipt):
    if cache.absolute() != cache.resolve():
        raise ValueError("恢复回执目录不能是链接。")
    try:
        receipt = fetch(recipient)
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as error:
        prior = []
        for path in cache.glob("*.json"):
            if not re.fullmatch(r"[a-f0-9]{64}\.json", path.name) or path.resolve() != path.absolute():
                continue
            try:
                row = json.loads(path.read_text("utf-8"))
                if row["remote_sha256"] == path.stem:
                    prior.append(verified_receipt(row, row["deployment_id"], recipient))
            except (ValueError, TypeError, KeyError, OSError):
                continue
        if not prior:
            raise error
        return max(prior, key=lambda r:datetime.fromisoformat(r["snapshot_at"])), "previously_verified_railway_log"
    if not cache.exists():
        try:
            private_directory(cache)
        except FileExistsError:
            pass
    target = cache / (receipt["remote_sha256"]+".json")
    with NamedTemporaryFile(dir=cache, delete=False) as tmp:
        tmp.write(json.dumps(receipt, sort_keys=True).encode("utf-8"))
        tmp.flush()
        os.fsync(tmp.fileno())
    try:
        os.link(tmp.name, target)
    except FileExistsError:
        pass
    finally:
        Path(tmp.name).unlink()
    return receipt, "railway_logs"


def verify_ciphertext(path, receipt):
    with path.open("rb") as stream:
        if (os.fstat(stream.fileno()).st_size != receipt["bytes"] or stream.readline(32) != b"age-encryption.org/v1\n"):
            raise ValueError("所选文件的大小或 age 格式与云端快照不符。")
        stream.seek(0)
        if hashlib.file_digest(stream, "sha256").hexdigest() != receipt["remote_sha256"]:
            raise ValueError("所选文件与独立云端回执的 SHA-256 不符。")


def acquisition_proof(path, retrieval, digest, incident, owner_confirmed):
    if owner_confirmed and path.absolute() == path.resolve() and path.parent == retrieval and path.name == digest+".age":
        stat = path.stat()
        created = getattr(stat, "st_birthtime", stat.st_ctime)
        if created >= incident.timestamp() and stat.st_nlink == 1:
            return FRESH_FETCH
    return "download_provenance_unverified"


def postgres_tools():
    return Path(find_spec("pgserver").origin).parent / "pginstall/bin"


def private_directory(path):
    path.mkdir(mode=0o700, exist_ok=False)
    if os.name == "nt":
        system = Path(os.environ["SYSTEMROOT"]) / "System32"
        owner = subprocess.check_output([system / "whoami.exe", "/user", "/fo", "csv", "/nh"])
        sid = next(csv.reader([owner.decode("ascii", errors="replace").strip()]))[-1]
        if not re.fullmatch(r"S-1-[0-9-]+", sid):
            raise RuntimeError("无法确认 Windows 演练目录的当前用户。")
        subprocess.run([system / "icacls.exe", str(path), "/inheritance:r", "/grant:r", f"*{sid}:(OI)(CI)F"],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


@contextmanager
def private_cluster(directory, pg):
    old = dict(os.environ)
    retained = {k:old[k] for k in ("SYSTEMROOT","WINDIR","COMSPEC","PATHEXT","PATH","LD_LIBRARY_PATH") if k in old}
    passphrase = secrets.token_urlsafe(40)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    data = directory / "postgres"
    def command(name, *args):
        binary = pg / (name + (".exe" if os.name == "nt" else ""))
        subprocess.run([binary, *args], cwd=directory, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=90)
    try:
        os.environ.clear()
        os.environ.update(retained, HOME=str(directory), USERPROFILE=str(directory), TEMP=str(directory), TMP=str(directory),
                          TMPDIR=str(directory), LANG="C", LC_ALL="C", PGHOST="127.0.0.1", PGPORT=str(port),
                          PGDATABASE="postgres", PGUSER="ceo_restore", PGPASSWORD=passphrase,
                          PGPASSFILE=str(directory / "no-pgpass"), CEO_AGENT_DB_BACKEND="postgres")
        # PostgreSQL 16 initdb on Windows requires a named file. This fresh local
        # cluster password is used once in the owner-only directory.
        with NamedTemporaryFile(dir=directory, delete=False) as pwfile:
            pwfile.write((passphrase+"\n").encode("ascii"))
        try:
            command("initdb", "-D", data, "--auth=scram-sha-256", "--pwfile", pwfile.name, "-U", "ceo_restore",
                    "--encoding=UTF8", "--no-locale")
        finally:
            Path(pwfile.name).unlink()
        (data / "postgresql.auto.conf").write_text("unix_socket_directories = ''\n", "ascii")
        try:
            command("pg_ctl", "-D", data, "-l", directory/"postgres.log", "-w", "start", "-o", f"-h 127.0.0.1 -p {port}")
            yield
        finally:
            if (data/"postmaster.pid").exists():
                command("pg_ctl", "-D", data, "-w", "-m", "fast", "stop")
    finally:
        os.environ.clear()
        os.environ.update(old)


def run_readonly_api(source, expected, dependencies=None):
    # Run the digest-verified release in a separate interpreter, without the checkout on its import path.
    if dependencies is not None:
        sys.path.insert(0, str(dependencies))
    sys.path.insert(0, str(source))
    import psycopg
    import uvicorn
    from fastapi import FastAPI, Request, Response
    from services.control_plane.main import create_app
    rules = {"/api/v1/projects/{project_id}", "/api/v1/tasks/{task_id}", "/api/v1/artifacts/{artifact_id}",
             "/api/v1/artifacts/{artifact_id}/download"}
    app = FastAPI(docs_url=None, openapi_url=None, redoc_url=None)
    app.router.routes.extend(r for r in create_app().routes if getattr(r, "path", "") in rules and r.methods == {"GET"})
    if len(app.routes) != 4:
        raise ValueError("恢复的发布包缺少核心只读路由。")
    for name, module in sys.modules.copy().items():
        filename = getattr(module, "__file__", None)
        if (filename and name.startswith(("services.", "packages.", "adapters."))
                and not Path(filename).resolve().is_relative_to(source.resolve())):
            raise ValueError("实际导入的业务代码与恢复发布目录不符。")
    proof = secrets.token_urlsafe(32)
    @app.middleware("http")
    async def local_check(request:Request, call_next):
        if not secrets.compare_digest(request.headers.get("X-Drill", ""), proof):
            return Response(status_code=403)
        return await call_next(request)
    with psycopg.connect(connect_timeout=5) as conn:
        if conn.execute("SHOW default_transaction_read_only").fetchone()[0] != "on":
            raise ValueError("还原数据库未设置为只读。")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, lifespan="off", access_log=False, log_level="error", proxy_headers=False))
        worker = Thread(target=server.run, kwargs={"sockets":[listener]}, daemon=True)
        worker.start()
        try:
            deadline = time.monotonic() + 15
            while not server.started and worker.is_alive() and time.monotonic() < deadline:
                time.sleep(.03)
            def get(path):
                conn = HTTPConnection("127.0.0.1", port, timeout=8)
                try:
                    conn.request("GET", "/api/v1/"+path, headers={"X-Drill":proof})
                    response = conn.getresponse()
                    if response.status != 200:
                        raise ValueError("只读 API 未返回 HTTP 200。")
                    return response.read()
                finally:
                    conn.close()
            pid, tid, aid = (expected[k] for k in ("project_id","task_id","artifact_id"))
            project = json.loads(get("projects/"+pid))
            task = json.loads(get("tasks/"+tid))
            artifact = json.loads(get("artifacts/"+aid))
            data = get("artifacts/"+aid+"/download")
            if (project["project_id"] != pid or project["metadata"].get("fixture") != "ceo-agent-cloud-business-v1"
                    or task["task_id"] != tid or task["project_id"] != pid or artifact["project_id"] != pid
                    or artifact["artifact_id"] != aid or artifact["attempt_id"] != "routine:"+expected["run_id"]
                    or hashlib.sha256(data).hexdigest() != expected["report_sha256"]
                    or artifact["sha256"] != expected["report_sha256"] or json.loads(data)["project_id"] != pid):
                raise ValueError("还原的业务记录与独立云端业务回执不符。")
            usable_at = datetime.now(UTC)
            usable_clock = time.monotonic()
        finally:
            server.should_exit = True
            worker.join(timeout=8)
    return {"http_routes_verified":4, "database_read_only":True, "usable_at":usable_at.isoformat(),
            "usable_clock":usable_clock, **expected}


def rebuild_runtime(source, dest):
    requirements = source/"requirements.txt"
    lines = requirements.read_text("utf-8").splitlines()
    if not lines or not all(re.fullmatch(r"[A-Za-z0-9_-]+(?:\[[A-Za-z0-9_,-]+\])?==[A-Za-z0-9.]+", r) for r in lines):
        raise ValueError("业务发布依赖必须是明确固定的 Wheel 包版本。")
    dest.mkdir(exist_ok=False)
    cache = ROOT/".tools/recovery-pip-cache"
    cache.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(requirements.read_bytes()).hexdigest()
    wheelhouse = ROOT/".tools/recovery-wheels"/f"{sys.implementation.cache_tag}-{sysconfig.get_platform()}-{key}"
    wheelhouse.parent.mkdir(parents=True, exist_ok=True)
    def inventory(directory):
        rows = {}
        for path in sorted(directory.glob("*.whl")):
            if path.resolve() != path.absolute():
                raise ValueError("恢复依赖缓存不能使用链接。")
            with path.open("rb") as fp:
                rows[path.name] = hashlib.file_digest(fp, "sha256").hexdigest()
        if not rows:
            raise ValueError("恢复依赖缓存为空。")
        return json.dumps(rows, sort_keys=True).encode("ascii")
    with (dest.parent/"dependencies.log").open("wb") as log:
        def pip(*args):
            subprocess.run([sys.executable,"-I","-m","pip","--isolated","--disable-pip-version-check","--no-input",
                            "--cache-dir",str(cache),*args,"--only-binary=:all:","-r",str(requirements)],
                           cwd=dest.parent, stdin=subprocess.DEVNULL, stdout=log, stderr=log, check=True, timeout=900)
        if not wheelhouse.exists():
            with TemporaryDirectory(dir=wheelhouse.parent) as stage:
                new = Path(stage)/"wheels"
                new.mkdir()
                pip("download","--index-url","https://pypi.org/simple","--dest",str(new))
                (new/"hashes.json").write_bytes(inventory(new))
                try:
                    new.rename(wheelhouse)
                except OSError:
                    if not wheelhouse.is_dir():
                        raise
        hashes = inventory(wheelhouse)
        if hashes != (wheelhouse/"hashes.json").read_bytes():
            raise ValueError("恢复依赖缓存的 Wheel 摘要不符。")
        pip("install","--no-index","--find-links",str(wheelhouse),"--ignore-installed","--no-compile","--target",str(dest))
    return hashlib.sha256(hashes).hexdigest()


def drill(encrypted, identity, receipt, expected, directory, *, pg, age, fresh_runtime=False, incident_clock=None,
          identity_text=None):
    sys.path.insert(0, str(ROOT / "deploy/cloud-business"))
    sys.path.insert(0, str(ROOT / "scripts"))
    from pg_recovery import restore_drill
    from master_railway_business import unpack_release
    begin = time.monotonic()
    verify_ciphertext(encrypted, receipt)
    private_directory(directory)
    with private_cluster(directory, pg):
        core_start = time.monotonic()
        recovered = directory / "restored"
        restored = restore_drill(encrypted, receipt["remote_sha256"], identity, recovered, age=age, pg_bin=pg,
                                 identity_text=identity_text)
        identity_text = None
        if (restored["release_sha256"] != receipt["release_sha256"] or not restored["source_counts_verified"]
                or not restored["reference_integrity_verified"]
                or datetime.fromisoformat(restored["snapshot_at"]) != datetime.fromisoformat(receipt["snapshot_at"])
                or ("source_cutoff" in receipt and restored.get("source_cutoff") != receipt["source_cutoff"])):
            raise ValueError("释放包、快照时间或数据库回执不符。")
        os.environ["PGDATABASE"] = restored["database"]
        source = directory / "verified-release"
        unpack_release((recovered / "ceo-release.zip").read_bytes(), restored["release_sha256"], source)
        args = [sys.executable,"-I","-B"]
        runtime_start = time.monotonic()
        wheel_manifest = None
        if fresh_runtime:
            dependency_dir = directory/"fresh-site"
            wheel_manifest = rebuild_runtime(source, dependency_dir)
            args.append("-S")
        runtime_seconds = time.monotonic()-runtime_start
        args += [str(Path(__file__).resolve()),"_read_api",str(source)]
        if fresh_runtime:
            args.append(str(dependency_dir))
        worker = subprocess.run(args,
                                input=json.dumps(expected), text=True, encoding="utf-8", capture_output=True, timeout=60)
        if worker.returncode:
            raise RuntimeError("恢复业务的四项回环 HTTP 检查未通过。")
        checked = json.loads(worker.stdout)
        readiness = checked.pop("usable_clock")
        ready_at = checked.pop("usable_at")
    return {**checked, "key":receipt["key"], "ciphertext_sha256":receipt["remote_sha256"],
            "snapshot_at":receipt["snapshot_at"], "release_sha256":restored["release_sha256"],
            "reference_integrity_verified":True, "snapshot_counts_verified":True,
            "core_api_verified_at":ready_at, "fresh_runtime":fresh_runtime, "runtime_rebuild_seconds":round(runtime_seconds,3),
            "runtime_wheel_manifest_sha256":wheel_manifest,
            "source_cutoff":restored["source_cutoff"], "source_cutoff_verified":restored["source_cutoff_verified"],
            "elapsed_to_core_http_seconds":(readiness-incident_clock) if incident_clock is not None else None,
            "database_and_artifacts_restore_seconds":restored["restore_seconds"],
            "preparation_seconds":round(core_start-begin, 3), "restore_and_api_seconds":round(readiness-core_start, 3),
            "preparation_and_restore_seconds":round(readiness-begin, 3), "service_rto_seconds":None, "business_rpo_seconds":None,
            "review_note":"未经人工抽验"}


def age_binary(target):
    from offsite_recovery_key import ARCHIVE, DIGEST, URL
    with (ARCHIVE.open("rb") if ARCHIVE.is_file() else urlopen(URL, timeout=45)) as src:
        data = src.read(24*1024*1024)
    if hashlib.sha256(data).hexdigest() != DIGEST:
        raise ValueError("官方 age 发行包校验失败。")
    with ZipFile(io.BytesIO(data)) as archive:
        target.write_bytes(archive.read("age/age.exe"))
    return target


def project_receipt():
    sys.path.insert(0, str(ROOT/"scripts"))
    public = ROOT / "data/offsite/recipient.txt"
    if not public.is_file():
        raise ValueError("本项目尚未登记机主恢复公钥。")
    return available_receipt(public.read_text("ascii").strip(), public.parent/"receipt-cache")


def main():
    import tkinter as tk
    from tkinter import filedialog, messagebox, simpledialog
    sys.path.insert(0, str(ROOT/"scripts"))
    app = tk.Tk()
    app.withdraw()
    record = None
    identity_text = None
    evidence = {}
    def save(state):
        if record is not None:
            temporary = record.with_suffix(".tmp")
            temporary.write_text(json.dumps({**evidence, "state":state}, ensure_ascii=False, indent=2), "utf-8")
            temporary.replace(record)
    try:
        chosen, via = project_receipt()
        formal = messagebox.askyesnocancel("CEO Agent 异地恢复演练",
            "已取得可信快照回执。\n"+chosen["key"]+"\n\n“是”开始模拟云业务不可用并计时，"
            "从加州桶重新下载，恢复到新的本地数据库和运行环境。线上服务照常运行。\n"
            "“否”使用事先取得的密文做局部恢复。")
        if formal is None:
            return 2
        start = datetime.now(UTC)
        clock = time.monotonic()
        parent = ROOT / "data/offsite/restore-drills"
        parent.mkdir(parents=True, exist_ok=True)
        if parent.resolve() != parent:
            raise ValueError("工程演练目录不能重定向到其他位置。")
        dest = parent / uuid4().hex
        private_directory(dest)
        record = dest/"receipt.json"
        evidence = {"deployment_id":chosen["deployment_id"], "key":chosen["key"], "receipt_source":via,
                    "ciphertext_sha256":chosen["remote_sha256"], "drill_started_at":start.isoformat(),
                    "mode":"full_cross_region" if formal else "prepositioned_ciphertext",
                    "drill_rpo_target":"unverified", "drill_rto_target":"unverified", "review_note":"未经人工抽验"}
        save("started")
        retrieval = dest/"retrieval"
        acquisition = "prepositioned_ciphertext"
        if formal:
            private_directory(retrieval)
            app.clipboard_clear()
            app.clipboard_append(str(retrieval))
            webbrowser.open(BUCKET_PAGE)
            messagebox.showinfo("从加州桶下载",
                "在已打开的 Railway Files 找到此对象。\n"+chosen["key"]+
                "\n\n用“另存为”保存到本次新建的空目录。目录已复制，可粘贴到保存窗口。\n"+str(retrieval)+
                "\n\n保留原文件名，下载完成后点击确定。")
        file = filedialog.askopenfilename(title="选择恢复密文", initialdir=str(retrieval if formal else parent.parent),
                                          filetypes=[("age 密文","*.age")])
        if not file:
            save("cancelled")
            return 2
        file = Path(file)
        verify_ciphertext(file, chosen)
        if formal:
            confirmed = messagebox.askyesno("核对取件来源", "本次所选密文是否由你刚从所示加州桶下载到本次的新目录？")
            acquisition = acquisition_proof(file, retrieval, chosen["remote_sha256"], start, confirmed)
        evidence.update(acquisition=acquisition, input_and_digest_seconds=round(time.monotonic()-clock,3),
                        download_provenance=("owner_confirmation_new_directory_creation_time_and_verified_ciphertext"
                                             if acquisition == FRESH_FETCH else acquisition))
        save("verified_ciphertext")
        identity_start = time.monotonic()
        note = messagebox.askyesnocancel("选择恢复私钥来源", "是：从手机私密笔记输入私钥。\n否：选择独立保管的离线文件。")
        owner = None
        if note is True:
            identity_text = simpledialog.askstring("输入恢复私钥", "打开手机私密笔记，输入完整恢复私钥（仅交给本机 age 程序）：",
                                                   show="*", parent=app)
        elif note is False:
            owner = filedialog.askopenfilename(title="选择自己独立保管的 age 恢复身份文件")
        if not owner and not identity_text:
            save("cancelled")
            return 2
        if owner and (Path(owner).resolve().is_relative_to(ROOT) or Path(owner).resolve() == file.resolve()):
            raise ValueError("请选择工程以外单独保管的恢复身份。")
        evidence["owner_identity_selection_seconds"] = round(time.monotonic()-identity_start,3)
        tools_start = time.monotonic()
        with TemporaryDirectory(dir=dest) as stage:
            age = age_binary(Path(stage)/"age.exe")
            pg = postgres_tools()
            evidence["recovery_tools_preparation_seconds"] = round(time.monotonic()-tools_start, 3)
            result = drill(file, Path(owner) if owner else None, chosen, EXPECTED, dest/"target", pg=pg, age=age,
                           fresh_runtime=formal, incident_clock=clock, identity_text=identity_text)
            identity_text = None
        targets = recovery_targets(start, result["elapsed_to_core_http_seconds"], acquisition, chosen, result)
        evidence.update(result, **targets)
        save("core_api_verified")
        labels = {"met":"达标", "exceeded":"超限", "unverified":"证据不足"}
        messagebox.showinfo("隔离恢复完成",
            "四项核心只读 HTTP 请求均已通过，演练数据库已停止。\n恢复点目标（24 小时）："+
            labels[targets["drill_rpo_target"]]+"\n恢复时间目标（4 小时）："+labels[targets["drill_rto_target"]]+
            "\n回执保存于 "+str(record))
        return 0
    except Exception as exc:
        evidence["error_type"] = type(exc).__name__
        save("failed")
        detail = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
        messagebox.showerror("恢复演练未完成", detail)
        return 1
    finally:
        identity_text = None
        app.destroy()


if __name__ == "__main__":
    if len(sys.argv) in (3,4) and sys.argv[1]=="_read_api":
        print(json.dumps(run_readonly_api(Path(sys.argv[2]), json.load(sys.stdin),
                                          Path(sys.argv[3]) if len(sys.argv)==4 else None)))
    elif sys.argv[1:] == ["--cache-receipt"]:
        try:
            latest, source = project_receipt()
        except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as error:
            state = ("owner_recipient_not_registered" if not (ROOT/"data/offsite/recipient.txt").is_file()
                     else "verified_receipt_unavailable")
            print(json.dumps({"available":False, "reason":state, "error_type":type(error).__name__,
                              "review_note":"未经人工抽验"}, ensure_ascii=False))
            raise SystemExit(3)
        print(json.dumps({"available":True, "receipt_source":source, "snapshot_at":latest["snapshot_at"],
                          "ciphertext_sha256":latest["remote_sha256"], "review_note":"未经人工抽验"}, ensure_ascii=False))
    else:
        raise SystemExit(main())
