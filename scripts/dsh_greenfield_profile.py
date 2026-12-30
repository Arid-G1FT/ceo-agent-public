"""Native local installer-only enrollment. A profile chooses binaries and a model route; it cannot spend."""
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
from uuid import UUID, uuid4

from scripts import local_kernel
from services.control_plane import owner_runtime, windows_consent
from services.control_plane.dsh_cold_scope import check,identity
from services.control_plane.host_common import fingerprint

KIND="DSH_FIRST_PARTY_INSTALLATION_ONLY_V1"
INSTALLED_KIND="DSH_OWNER_SELECTED_INSTALLED_L1_V1"


def _path(key):
    check(os.name=="nt" and str(UUID(key))==key and UUID(key).version==4,"original Windows installation id required")
    root=Path(os.environ["LOCALAPPDATA"])/"CEO-Agent"/"dsh-first-party-v1"
    check(root.is_absolute() and root.resolve()==root,"redirected owner installation directory")
    return root/key/"profile.dpapi"


def verify_files(cfg,presenter):
    check(set(cfg)-{"python_venv"}=={"python_sha","program","program_sha","archive_sha","consent_sha","credential_home","key_env",
                     "selected_model","effort","sdk_output_tokens"},"unsupported installed profile")
    from scripts.dsh_greenfield_source import venv_spec
    venv_spec(cfg)
    from services.control_plane.native_direct_meter import ROUTE
    model=cfg["selected_model"]
    check(type(model) is dict and set(model)=={"id","name","input","reasoningEfforts"} and
          (model["id"],cfg["effort"])==ROUTE[1:] and type(model["name"]) is str and 0<len(model["name"])<=128
          and type(model["input"]) is list and bool(model["input"]) and set(model["input"])<={"text","image"}
          and type(model["reasoningEfforts"]) is dict and model["reasoningEfforts"].get(cfg["effort"])==cfg["effort"]
          and all(isinstance(k,str) and re.fullmatch("[a-z-]{1,32}",k) and
                  (v is None or isinstance(v,str) and re.fullmatch("[a-z-]{1,32}",v)) for k,v in model["reasoningEfforts"].items())
          and type(cfg["sdk_output_tokens"]) is int and 16<=cfg["sdk_output_tokens"]<=120000 and
          isinstance(cfg["key_env"],str) and re.fullmatch("[A-Z][A-Z0-9_]{2,95}",cfg["key_env"]),
          "only the installed non-secret provider metadata are accepted")
    check(cfg["consent_sha"]==presenter and windows_consent.pinned(presenter),
          "presenter must match the desktop installer's independently verified pin")
    prog=Path(cfg["program"]); cred=Path(cfg["credential_home"])
    check(cred.is_dir() and cred.is_absolute() and cred.resolve(strict=True)==cred,"official credential directory required")
    for file,sha in ((prog,cfg["program_sha"]),(prog.parent/"resources/app.asar",cfg["archive_sha"]),
                     (Path(sys.executable).resolve(strict=True),cfg["python_sha"])):
        identity(file)
        with file.open("rb") as handle:
            check(re.fullmatch("[a-f0-9]{64}",sha) and hashlib.file_digest(handle,"sha256").hexdigest()==sha,
                  "installed source does not match an independently enrolled pin")


def _enroll_verified(cfg, *, build, presenter_sha, material_sha, check_material):
    """Existing catalog-qualified installer enrollment; byte format unchanged."""
    return _enroll_terms(cfg,build=build,presenter_sha=presenter_sha,material_sha=material_sha,check_material=check_material)


def _enroll_terms(cfg, *, build, presenter_sha, material_sha, check_material, installed_evidence=None):
    local_kernel.verify_release(local_kernel.ROOT,build)
    verify_files(cfg,presenter_sha)
    key=str(uuid4());dest=_path(key)
    check_material()
    terms=dict(kind=KIND,id=key,build=build,installation=cfg,authority="NONE",release_material=material_sha)
    # Does not display or read API key values. No project, spending or execution is authorized.
    title="登记本机 DSH 安装（不启动项目、不付费）"
    detail="只固定列出的解释器、宿主、模型及发行版；项目范围及任何 API 费用须另行核准。\r\n"
    if installed_evidence is not None:
        check(type(installed_evidence) is dict and set(installed_evidence)=={"host","interpreter"},"incomplete installed-host source evidence")
        terms.update(kind=INSTALLED_KIND,installed_evidence=installed_evidence)
        title="选择已安装的 DSH 原生宿主（L1，不启动项目、不付费）"
        detail="核对已验证的签名程序、供应方 ASAR 内容、已签名相邻代码及本人选择固定的本地启动数据；不是发行版认证，也不授权工单及费用。\r\n"
    windows_consent.request(presenter_sha,title,detail+json.dumps(terms,ensure_ascii=False,sort_keys=True))
    verify_files(cfg,presenter_sha);local_kernel.verify_release(local_kernel.ROOT,build)
    check_material()
    blob=owner_runtime._crypt(json.dumps({**terms,"digest":fingerprint(terms)},sort_keys=True).encode())
    # Allocate an exclusively-owned staging tree first, so even failure *inside* ACL setup can only
    # leave debris in our own disposable directory. Never rmdir an unproven final UUID on failure.
    root = dest.parent.parent
    root.mkdir(parents=True, exist_ok=True)
    check(root.resolve(strict=True)==root, "redirected owner installation root")
    with TemporaryDirectory(prefix=".preparing-",dir=root) as staging:
        secured = Path(staging)/"installation"
        owner_runtime._private_dir(secured)
        with (secured/dest.name).open("xb") as out:
            out.write(blob);out.flush();os.fsync(out.fileno())
        if os.path.lexists(dest.parent):
            raise FileExistsError("installation id already in use")
        if installed_evidence is not None:check_material()
        # Windows rename is atomic no-replace, including a concurrently created empty destination.
        # Linux is used only by inert source tests; the production entry rejects non-Windows.
        os.rename(secured, dest.parent)
    return key


def load(key,build, *, retain=None, native_checks=None):
    path=_path(key)
    raw=owner_runtime._read_file(path)
    t=json.loads(owner_runtime._crypt(raw,decrypt=True)); stamp=t.pop("digest")
    fields={"kind","id","build","installation","authority","release_material"}
    kind=t.get("kind")
    check(kind in {KIND,INSTALLED_KIND} and t.keys()==(fields|{"installed_evidence"} if kind==INSTALLED_KIND else fields)
          and (t["id"],t["build"],t["authority"],stamp)==(key,build,"NONE",fingerprint(t)),
          "wrong or changed first-party enrollment")
    from scripts import dsh_release_material as material
    check(hashlib.sha256(material.encoded(material.inventory(local_kernel.ROOT,build))).hexdigest()==t["release_material"],
          "released UI or consent material changed since enrollment")
    cfg=t["installation"]
    verify_files(cfg,cfg["consent_sha"])
    if kind==INSTALLED_KIND:
        from scripts.dsh_installed_host import installed_host_scope,current_interpreter_scope
        from contextlib import ExitStack
        source=t["installed_evidence"]
        check(type(source) is dict and set(source)=={"host","interpreter"},"incomplete enrolled native source")
        host=source["host"];interp=source["interpreter"]
        check(type(host) is dict and type(interp) is dict and (cfg["program_sha"],cfg["archive_sha"])==(host.get("program_sha"),host.get("archive_sha"))
              and cfg["python_sha"]==interp.get("interpreter",{}).get("sha256")
              and cfg.get("python_venv")==interp.get("python_venv"),"different enrolled installed-host source")
        def attach(stack):
            _,host_check=stack.enter_context(installed_host_scope(Path(cfg["program"]),host))
            _,interp_check=stack.enter_context(current_interpreter_scope(interp))
            if native_checks is not None:native_checks.extend((host_check,interp_check))
        if retain is None:
            with ExitStack() as stack:attach(stack)
        else:attach(retain)
    return cfg
