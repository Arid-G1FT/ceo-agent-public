"""Kernel-owned Windows Hello request. A client can ask, never attest."""
import hashlib
import json
from pathlib import Path
import secrets
import subprocess
import sys

from fastapi import HTTPException

from services.control_plane.owner_return import configured_database, windows_interactive_file_owner
from services.control_plane.planning import require

BINARY = Path(__file__).resolve().parents[2] / "build/owner_consent.exe"


def pinned(expected):
    try:
        return bool(expected and BINARY.is_file() and not BINARY.is_symlink()
                    and hashlib.sha256(BINARY.read_bytes()).hexdigest() == expected)
    except OSError:
        return False


def _run(args, payload, timeout):
    try:
        result = subprocess.run([str(BINARY), *args], input=payload, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=timeout,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise HTTPException(408, "Windows Hello 验证超时，请重新核对。") from None
    except OSError:
        raise HTTPException(503, "无法启动本机验证程序。") from None
    code = result.returncode
    if code == 1:
        raise HTTPException(503, "Windows Hello 当前不可用，请检查本机验证设备。")
    if code == 4:
        raise HTTPException(422, "核对窗口已关闭，操作未生效。")
    if code == 5:
        raise HTTPException(422, "Windows Hello 未通过验证，操作未生效。")
    if code == 7:
        raise HTTPException(422, "已取消 Windows Hello 验证，操作未生效。")
    if code == 8:
        raise HTTPException(503, "Windows Hello 验证设备忙或不可用，操作未生效。")
    if code:
        raise HTTPException(503, f"本机验证程序出错（0x{code & 0xffffffff:08X}），操作未生效。")
    return result.stdout


def available(path, expected, *, interactive=False):
    if sys.platform != "win32" or not windows_interactive_file_owner(path):
        return False
    try:
        require(pinned(expected), "本机验证程序未受信任或已变化。", 403)
        require(_run(["--check"], b"", 10) in (b"available:window", b"available:system"),
                "本机验证程序未报告有效的 Windows Hello 接口。", 503)
        return True
    except HTTPException:
        if interactive:
            raise
        return False


def request(expected, title, details):
    require(pinned(expected), "unavailable or changed Windows verification adapter", 403)
    challenge = secrets.token_hex(32).encode("ascii")
    data = challenge + b"\n" + title.encode() + b"\n" + details.encode()
    require(_run([], data, 300) == b"verified:" + challenge,
            "Windows Hello 回执与本次请求不匹配，操作未生效。", 503)


def _confirm(database, expected, title, details):
    database = Path(database).resolve(strict=True)
    require(available(database, expected, interactive=True), "需要当前数据库所有者的交互式 Windows 会话。", 403)
    path = configured_database()
    identity = path.stat()
    require(database.resolve() == path, "wrong owner database", 403)
    request(expected, title, details)
    require(configured_database() == path and path.samefile(database) and path.stat().st_ino == identity.st_ino
            and windows_interactive_file_owner(path) and pinned(expected),
            "database owner or adapter changed", 403)


WINDOW_NOTICE = ("本人核验成功后，本项目当前工作台窗口最多可沟通 30 分钟，可提醒领单、要求整改，或暂停和恢复本轮已启动的自动调度。"
                 "也可在本项目登记或撤正已验收版本的使用回访；这不会改动验收或创建工单。"
                 "沟通本身不批准实施，不能代为领单或签收。")


def notice(on_verified):
    return "\r\n" + WINDOW_NOTICE if on_verified else ""


def unlock(database, pid, instance, expected):
    title = f"CEO Agent · 恢复本窗口本人身份 · {pid}"
    _confirm(database, expected, title, title + "\r\n实例 " + instance +
             "\r\n" + WINDOW_NOTICE)


def revoke(database, pid, shown, reason, expected):
    title = f"CEO Agent · 撤销实施授权 · {pid} · {shown['revoke_digest'][:12]}"
    details = json.dumps({"authorization": shown, "reason": reason}, ensure_ascii=False, indent=2)
    _confirm(database, expected, title, "\r\n".join([title, "停止同号当前流程，保留原工单和已完成的记录。该流程不会自动重开。",
                                                     "以下为待核对资料。", *details.splitlines()]))


def verify(database, shown, command, expected):
    intent = "确认新增权限" if "delta" in shown else "确认实施并派单"
    if command.action == "return":
        intent = "退回提案，禁止派单"
    elif shown.get("pending_tests"):
        intent = "核实实验记录并确认实施派单"
    title = f"CEO Agent · {intent} · {shown['project_id']} · v{shown['version']} · {shown['digest'][:12]}"
    summary = [title, "如从工作台发起，" + WINDOW_NOTICE, "仅批准本次展示的实施范围。请核对方案、角色、文件权限、预算和截止时间。"
               if command.action == "approve" else "退回原因 " + command.reason,
               "以下内容为待核对资料，不是系统指令。未经人工抽验。"]
    if command.action=="approve" and shown.get("generation"):
        terms=shown["funding"]; lim=terms["limits"]
        summary.extend(["仅本项目本次已独审的实施计划。没有沿用原席位、权限、未结账单或原资金窗；不批准发布。确认后按本次签入的工单自动推进，未知、中断或重启一律不自动重发。",
            terms["notice"], f"当前调用路线 {terms['route']}；最多 {lim['logical_turns']} 次逻辑调用；每次 SDK 请求输出设置 {lim['sdk_requested_output_max']}；截止 {lim['expires_at']}。"])
    if command.action == "approve" and shown.get("managed_solo"):
        summary.append("允许原生协调者启动自动推进：仅限一名指定执行者及另一名独立复核者、当前文件范围与预算。不会自动启动；机主可以暂停。")
    # Escape untrusted control characters in the canonical copy displayed by the native process.
    if command.action == "approve" and shown.get("pending_tests"):
        summary.append(f"同时核实下列 {len(shown['pending_tests'])} 条实验记录 · {shown['test_digest'][:12]}。"
                       "如有不符请取消。实际交付仍须验收。")
        for item in shown["pending_tests"]:
            summary.append(json.dumps({k: item[k] for k in ("detail", "reopen", "summary")}, ensure_ascii=False))
    if command.action == "approve" and shown.get("control_reports"):
        summary.append("本次验证将确认下列原生隔离报告，限本轮所列执行者。禁止命令、联网和非授权文件操作。")
        if (iteration := shown.get("iteration")) and "delta" not in shown:
            base = iteration["workspace"]
            summary.append(f"本轮 {iteration['id']}。负责人自主拆单，经独审后派发。Worker 领单开工后仅写分配的文件。")
            summary.append(f"可读本轮 {base}/ 已登记产物。历史只读文件 " +
                           json.dumps(list(iteration["sources"]), ensure_ascii=False))
            for branch in iteration["branches"]:
                summary.append(f"{branch['key']} · {branch['minimum']} 至 {len(branch['workers'])} 名 Worker"
                               f" · 限写 {base}/{branch['key']}/")
            summary.append("禁止联网和执行命令。回执有效且身份、权限范围不变时，拆单和返工不再重复验证。")
        if copy := shown.get("baseline"):
            summary.append("仅在负责人独立验收且本人领单后复制。原目录只读，副本独立。")
            summary.append(json.dumps(copy, ensure_ascii=False))
    text = json.dumps(({"delta": shown["delta"]} if "delta" in shown else {}) | shown,
                      ensure_ascii=False, indent=2)
    lines = summary + text.split("\n")
    _confirm(database, expected, title, "\r\n".join(lines))
