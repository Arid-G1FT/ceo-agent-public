"""Let the owner keep an age identity separately and register only its public recipient."""
from hashlib import sha256
import io
import os
from pathlib import Path
import re
import secrets
import subprocess
from tempfile import NamedTemporaryFile, TemporaryDirectory
from urllib.request import urlopen
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / ".tools/age-1.3.2/age-v1.3.2-windows-amd64.zip"
DIGEST = "f48d8f8f9ebe903ab5027ed067652f2cc1db94bc206976430133b905dcd8e8c7"
URL = "https://github.com/FiloSottile/age/releases/download/v1.3.2/age-v1.3.2-windows-amd64.zip"


def public_recipient(output):
    matches = re.findall(r"^Public key: (age1[023456789acdefghjklmnpqrstuvwxyz]{58})$", output, re.MULTILINE)
    if len(matches) != 1:
        raise ValueError("工具未返回可识别的 age 公钥。请保管已经生成的离线文件。")
    return matches[0]


def keygen_binary():
    with (ARCHIVE.open("rb") if ARCHIVE.is_file() else urlopen(URL, timeout=45)) as source:
        data = source.read(24 * 1024 * 1024)
    if sha256(data).hexdigest() != DIGEST:
        raise ValueError("恢复工具校验失败。")
    with ZipFile(io.BytesIO(data)) as bundle:
        return bundle.read("age/age-keygen.exe")


def generate(identity=None):
    ARCHIVE.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=ARCHIVE.parent) as stage:
        keygen = Path(stage) / "age-keygen.exe"
        keygen.write_bytes(keygen_binary())
        result = subprocess.run([keygen, "-o", identity] if identity is not None else [keygen],
                                stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL if identity is not None else subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, encoding="utf-8", timeout=30)
    if result.returncode:
        raise RuntimeError("未能创建恢复文件。请选择可写的离线介质和未使用的文件名。")
    public = public_recipient(result.stderr)
    if identity is not None:
        return public
    private = re.findall(r"^AGE-SECRET-KEY-1[023456789ACDEFGHJKLMNPQRSTUVWXYZ]{58}$", result.stdout, re.MULTILINE)
    if len(private) != 1:
        raise ValueError("工具未返回完整的恢复私钥，未登记公钥。")
    return private[0], public


def prepare(project, identity, generator):
    project = project.resolve()
    identity = identity.resolve()
    if identity.is_relative_to(project):
        raise ValueError("请选择由你独立保管的离线位置，例如已插入的 U 盘。")
    public = project / "data/offsite/recipient.txt"
    if public.exists() or identity.exists():
        raise FileExistsError("工程已登记公钥，或所选文件名已被使用。")
    key = generator(identity)
    return publish(public, key)


def publish(public, key):
    if not re.fullmatch(r"age1[023456789acdefghjklmnpqrstuvwxyz]{58}", key):
        raise ValueError("公钥格式无效，未登记。")
    public.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=public.parent, delete=False) as candidate:
        candidate.write((key + "\n").encode("ascii"))
        staged = Path(candidate.name)
    try:
        os.link(staged, public)  # Publish the complete public value without overwriting another registration.
    finally:
        staged.unlink()
    return public


def prepare_note(project, confirm, generator=generate):
    public = project.resolve() / "data/offsite/recipient.txt"
    if public.exists():
        raise FileExistsError("工程已登记公钥，不能覆盖。")
    private, key = generator()
    try:
        saved = confirm(private)
        if saved is None:
            return None
        if not secrets.compare_digest(saved.strip().encode("utf-8"), private.encode("ascii")):
            raise ValueError("重新输入的私钥不一致，未登记公钥。请重新准备并保存新私钥。")
        return publish(public, key)
    finally:
        private = saved = None


def confirm_note(window, private):
    import tkinter as tk
    from tkinter import simpledialog
    class SaveNote(simpledialog.Dialog):
        def body(self, frame):
            tk.Label(frame, text="将下面完整一行保存到手机私密笔记。\n不要发送到聊天、邮件或截图。\n"
                     "保存并关闭笔记后，点确定；下一步需要重新打开笔记输入核对。").pack(padx=16, pady=12)
            self.key = tk.Entry(frame, width=78, font=("Consolas", 11))
            self.key.insert(0, private)
            self.key.configure(state="readonly")
            self.key.pack(padx=16, pady=12)
        def apply(self):
            self.result = True
    if not SaveNote(window, "保存恢复私钥到手机").result:
        return None
    return simpledialog.askstring("从已保存的笔记核对", "请重新打开手机私密笔记，输入完整恢复私钥：",
                                  show="*", parent=window)


def main():
    import tkinter as tk
    from tkinter import filedialog, messagebox
    window = tk.Tk()
    window.withdraw()
    try:
        note = messagebox.askyesnocancel("选择恢复私钥保管方式",
            "是：保存到手机私密笔记，重新输入核对后登记公钥。\n否：保存为自己独立保管的离线文件。\n"
            "手机笔记请先启用隐私密码；如已开启笔记云同步，私钥也会随之同步。")
        if note is None:
            return 2
        if note:
            public = prepare_note(ROOT, lambda private: confirm_note(window, private))
        else:
            name = filedialog.asksaveasfilename(title="在自己保管的离线位置选择新的恢复文件",
                                              initialfile="CEO-Agent-recovery-age.txt", defaultextension=".txt")
            if not name:
                return 2
            public = prepare(ROOT, Path(name), generate)
        if public is None:
            return 2
        messagebox.showinfo("恢复公钥已登记", f"工程公钥已保存到 {public}。\n请保管好手机私密笔记或离线文件。")
        return 0
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        messagebox.showerror("未登记恢复公钥", str(exc) if isinstance(exc, (ValueError, FileExistsError))
                             else "准备未完成，请检查本机恢复工具和写入权限后重试。")
        return 1
    finally:
        window.destroy()


if __name__ == "__main__":
    raise SystemExit(main())
