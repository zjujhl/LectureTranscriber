"""Second half of the installer: downloads, packages, self-test, shortcuts.

Started by the setup window with the bundled Python. Lines starting with @@ are JSON for the window, everything else goes
to install.log. It can be run again at any time: finished parts are skipped, broken downloads continue.
"""
import base64
import ctypes
import errno
import hashlib
import json
import os
import random
import re
import shutil
import ssl
import subprocess
import sys
import threading
import time
import urllib.request
import winreg
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
VENV = os.path.join(ROOT, ".venv")
PY = os.path.join(VENV, "Scripts", "python.exe")
TITLE = "课堂视频转文字"
APP_ID = "LectureTranscriber"
VERSION = "1.0"
CHUNK = 8 << 20
CONNECTIONS = 16
NO_WINDOW = subprocess.CREATE_NO_WINDOW
INDEXES = ("https://pypi.tuna.tsinghua.edu.cn/simple/", "https://mirrors.aliyun.com/pypi/simple/", "https://pypi.org/simple/")
STEPS = dict(download=(0.0, 0.80), packages=(0.80, 0.93), test=(0.93, 0.99), finish=(0.99, 1.0))


class Stop(Exception):
    """The message is shown to the user as it is."""


# ---------- talking to the window ----------

log_lock = threading.Lock()


def log(*words):
    with log_lock, open(os.path.join(ROOT, "install.log"), "a", encoding="utf-8") as f:
        f.write(time.strftime("%H:%M:%S ") + " ".join(str(w) for w in words) + "\n")


def emit(**m):
    print("@@" + json.dumps(m), flush=True)


def show(step, frac, title, detail=""):
    a, b = STEPS[step]
    emit(frac=round(a + (b - a) * min(max(frac, 0), 1), 4), title=title, detail=detail)


class Ticker:
    """Keeps the bar and the clock moving during a step that does not report its own progress."""

    def __init__(self, step, title, start, end, expected):
        self.args, self.over = (step, title, start, end, expected), threading.Event()

    def __enter__(self):
        threading.Thread(target=self.run, daemon=True).start()

    def __exit__(self, *_):
        self.over.set()

    def run(self):
        step, title, start, end, expected = self.args
        t = time.time()
        while True:
            el = time.time() - t
            show(step, start + (end - start) * (1 - 2 ** (-2 * el / expected)), title, f"已用 {span(el)}")
            if self.over.wait(1):
                return


def span(sec):
    return f"{int(sec)} 秒" if sec < 60 else f"{round(sec / 60)} 分钟" if sec < 3600 else f"{int(sec // 3600)} 小时 {int(sec % 3600 // 60)} 分"


# ---------- downloads ----------

def openers():
    """A direct connection, and the system proxy when one is set."""
    ctx = ssl.create_default_context()
    try:  # a fresh Windows does not have every root certificate yet
        from pip._vendor import certifi
        ctx.load_verify_locations(certifi.where())
    except Exception as e:
        log("no certificate bundle", e)
    tls = urllib.request.HTTPSHandler(context=ctx)
    res = [urllib.request.build_opener(urllib.request.ProxyHandler({}), tls)]
    if urllib.request.getproxies():
        res.append(urllib.request.build_opener(tls))
    return res


class Source:
    """One address of a file. speed is the recent throughput of a connection in bytes per second, 0 when it does not work."""

    def __init__(self, url, opener):
        self.url, self.opener, self.speed = url, opener, 0.0

    def open(self, a, b, timeout=25):
        q = urllib.request.Request(self.url, headers={"User-Agent": "Mozilla/5.0", "Range": f"bytes={a}-{b}"})
        r = self.opener.open(q, timeout=timeout)
        if r.status != 206:
            r.close()
            raise OSError(f"status {r.status}")
        return r

    def probe(self, size):
        t, n = time.time(), 0
        try:
            with self.open(0, (1 << 20) - 1, 12) as r:
                if int(r.headers["Content-Range"].split("/")[-1]) != size:
                    raise OSError("another size")
                while time.time() - t < 8 and (b := r.read(1 << 16)):
                    n += len(b)
            self.speed = n / max(time.time() - t, 0.001)
        except Exception as e:
            log("source does not work:", self.url, type(e).__name__, e)


class Item:
    def __init__(self, d):
        self.path = os.path.join(ROOT, *d["path"].split("/"))
        self.size, self.sha, self.urls = d["size"], d["sha256"], d["urls"]
        self.part, self.state = self.path + ".part", self.path + ".json"
        self.done, self.sources = set(), []

    def ready(self):
        return os.path.exists(self.path) and os.path.getsize(self.path) == self.size

    def length(self, i):
        return min(self.size, (i + 1) * CHUNK) - i * CHUNK


class Downloader:
    def __init__(self, items, conns=CONNECTIONS):
        self.items, self.conns, self.lock = items, conns, threading.Lock()
        self.have, self.total = 0, sum(x.size for x in items)
        self.alive, self.fatal, self.over = time.time(), None, threading.Event()

    def pick(self, item):
        good = [s for s in item.sources if s.speed > 0]
        if not good:
            return random.choice(item.sources)
        top = max(s.speed for s in good)
        return random.choices(good, [max(s.speed, top * 0.03) for s in good])[0]

    def chunk(self, item, i):
        a, need, got, wait = i * CHUNK, item.length(i), 0, 1
        while got < need:
            if self.fatal:
                return
            s = self.pick(item)
            t, before = time.time(), got
            try:
                with s.open(a + got, a + need - 1) as r, open(item.part, "r+b") as f:
                    f.seek(a + got)
                    while got < need and not self.fatal:
                        b = r.read(min(1 << 17, need - got))
                        if not b:
                            break
                        f.write(b)
                        got += len(b)
                        with self.lock:
                            self.have += len(b)
                            self.alive = time.time()
                        el = time.time() - t
                        if el > 30 and (got - before) / el < 20000 and len(item.sources) > 1:
                            raise OSError("too slow")
                now = (got - before) / max(time.time() - t, 0.001)
                s.speed = 0.7 * s.speed + 0.3 * now if s.speed else now
            except Exception as e:
                if getattr(e, "errno", None) == errno.ENOSPC:
                    self.fatal = "硬盘空间不够了。腾出一些空间后点“重试”，会接着下载。"
                    return
                s.speed *= 0.4
                log("chunk", os.path.basename(item.path), i, s.url.split("/")[2], type(e).__name__, e)
            if got > before:
                wait = 1
            elif time.time() - self.alive > 300:
                self.fatal = "网络断开太久了。检查网络后点“重试”，会接着下载。"
            else:
                time.sleep(wait)
                wait = min(wait * 2, 10)
        with self.lock:
            item.done.add(i)
            with open(item.state + ".tmp", "w") as f:
                json.dump(sorted(item.done), f)
            os.replace(item.state + ".tmp", item.state)

    def report(self):
        marks = []
        while not self.over.wait(1):
            marks = (marks + [(time.time(), self.have)])[-20:]
            sec = marks[-1][0] - marks[0][0]
            speed = (marks[-1][1] - marks[0][1]) / sec if sec else 0
            detail = f"{self.have / 1e9:.2f} / {self.total / 1e9:.2f} GB"
            if speed > 1000:
                detail += f"　{speed / 1e6:.1f} MB/s　约剩 {span(max(60, (self.total - self.have) / speed))}"
            show("download", 0.98 * self.have / self.total, "正在下载模型和运行环境", detail)

    def run(self):
        ops, jobs = openers(), []
        show("download", 0, "正在选择下载源")
        for it in self.items:
            if it.ready():
                it.sources = []
                self.have += it.size
                continue
            os.makedirs(os.path.dirname(it.path), exist_ok=True)
            try:
                with open(it.state) as f:
                    it.done = set(json.load(f)) if os.path.getsize(it.part) == it.size else set()
            except (OSError, ValueError):
                it.done = set()
            if not it.done:
                try:
                    with open(it.part, "wb") as f:
                        f.truncate(it.size)
                except OSError:
                    raise Stop("硬盘空间不够，或者这个文件夹不能写入。")
            it.sources = [Source(u, o) for u in it.urls for o in ops]
            self.have += sum(it.length(i) for i in it.done)
            jobs += [(i, it) for i in range((it.size + CHUNK - 1) // CHUNK) if i not in it.done]
        with ThreadPoolExecutor(16) as ex:
            list(ex.map(lambda p: p[0].probe(p[1]), [(s, it.size) for it in self.items for s in it.sources]))
        for it in self.items:
            for s in it.sources:
                log("source", f"{s.speed / 1e6:.2f} MB/s", s.url)
            if it.sources and not any(s.speed for s in it.sources):
                raise Stop("连不上下载服务器。检查网络后点“重试”。")
        jobs.sort(key=lambda j: j[0])  # all files at once, so that every server stays busy
        self.alive = time.time()
        threading.Thread(target=self.report, daemon=True).start()
        try:
            with ThreadPoolExecutor(self.conns) as ex:
                for f in [ex.submit(self.chunk, it, i) for i, it in jobs]:
                    f.result()
        finally:
            self.over.set()
        if self.fatal:
            raise Stop(self.fatal)
        return self.verify()

    def verify(self):
        """Every byte is checked, so it does not matter which server it came from. Returns the files that were wrong."""
        bad, n = [], 0
        for it in self.items:
            if not it.sources:
                continue
            h = hashlib.sha256()
            with open(it.part, "rb") as f:
                while b := f.read(8 << 20):
                    h.update(b)
                    n += len(b)
                    if n % (256 << 20) < (8 << 20):
                        show("download", 0.98 + 0.02 * n / self.total, "正在校验下载的文件")
            if h.hexdigest() == it.sha:
                os.replace(it.part, it.path)
            else:
                log("wrong content", it.path, h.hexdigest())
                os.remove(it.part)
                bad.append(it)
            if os.path.exists(it.state):
                os.remove(it.state)
        return bad


def download(items):
    bad = Downloader(items).run()
    if bad:  # once more, only from the first address: the publisher's own
        for it in bad:
            it.urls, it.done = it.urls[:1], set()
        if Downloader(bad).run():
            raise Stop("下载的文件校验不通过，可能是网络被干扰。换个网络后点“重试”。")


# ---------- running programs ----------

def clean_env(**more):
    """The computer's own Python or pip settings must not reach ours."""
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("PYTHON", "PIP_", "VIRTUAL_ENV", "CONDA", "UV_"))}
    env.update(PYTHONUTF8="1", PIP_CONFIG_FILE="nul", PIP_CACHE_DIR=os.path.join(HERE, "pip-cache"), **more)
    return env


def run(cmd, on_line=None, **env):
    p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd=HERE,
                         env=clean_env(**env), creationflags=NO_WINDOW)
    lines = []
    for raw in p.stdout:
        line = raw.decode("utf-8", "replace").rstrip()
        lines.append(line)
        if not line.startswith("@@"):
            log("|", line)
        if on_line:
            on_line(line)
    return p.wait(), lines


def powershell(script):
    script = "$ErrorActionPreference='Stop';[Console]::OutputEncoding=[Text.Encoding]::UTF8;" + script
    code, out = run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand",
                     base64.b64encode(script.encode("utf-16-le")).decode()])
    return code, [s for s in out if not s.startswith(("#< CLIXML", "<Objs "))]  # progress notes of PowerShell itself


def quoted(s):
    return "'" + s.replace("'", "''") + "'"


# ---------- Windows components that are missing on some computers ----------

def dll_version(name):
    path = os.path.join(os.environ["SystemRoot"], "System32", name)
    v = ctypes.WinDLL("version")
    n = v.GetFileVersionInfoSizeW(path, None)
    if not n:
        return 0, 0
    buf, p, size = ctypes.create_string_buffer(n), ctypes.c_void_p(), ctypes.c_uint()
    v.GetFileVersionInfoW(path, 0, n, buf)
    v.VerQueryValueW(buf, "\\", ctypes.byref(p), ctypes.byref(size))
    ms = ctypes.cast(p, ctypes.POINTER(ctypes.c_uint32))[2]
    return ms >> 16, ms & 0xFFFF


def has_webview():
    key = r"Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
    for hive, path in ((winreg.HKEY_LOCAL_MACHINE, "SOFTWARE\\WOW6432Node\\" + key), (winreg.HKEY_LOCAL_MACHINE, "SOFTWARE\\" + key),
                       (winreg.HKEY_CURRENT_USER, "Software\\" + key)):
        try:
            with winreg.OpenKey(hive, path) as k:
                if winreg.QueryValueEx(k, "pv")[0] not in ("", "0.0.0.0"):
                    return True
        except OSError:
            pass
    return False


def microsoft_setup(name, url, *args):
    """Download a setup program from Microsoft, check that Microsoft signed it, run it."""
    path = os.path.join(HERE, name)
    for op in openers():
        try:
            with op.open(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=30) as r, open(path, "wb") as f:
                shutil.copyfileobj(r, f)
            break
        except OSError as e:
            log("download failed", url, e)
    else:
        return False
    code, out = powershell(f"$s=Get-AuthenticodeSignature -LiteralPath {quoted(path)};"
                           "if($s.Status -eq 'Valid' -and $s.SignerCertificate.Subject -match 'O=Microsoft Corporation'){'signed'}")
    ok = code == 0 and "signed" in out and run([path, *args])[0] in (0, 1638, 3010)
    os.remove(path)
    return ok


def components():
    if dll_version("msvcp140.dll") < (14, 30):
        show("packages", 0, "正在安装微软 VC++ 运行库", "如果弹出确认窗口，请点“是”")
        if not microsoft_setup("vc_redist.x64.exe", "https://aka.ms/vs/17/release/vc_redist.x64.exe", "/install", "/passive", "/norestart"):
            raise Stop("微软 VC++ 运行库没有装上。点“重试”，弹出确认窗口时请点“是”。")
    if not has_webview():
        show("packages", 0, "正在安装微软 WebView2（窗口界面需要它）")
        if not microsoft_setup("webview2.exe", "https://go.microsoft.com/fwlink/p/?LinkId=2124703", "/silent", "/install"):
            raise Stop("微软 WebView2 没有装上。检查网络后点“重试”。")


# ---------- packages ----------

def packages_key():
    h = hashlib.sha256()
    for n in ("requirements.txt", "downloads.json"):
        with open(os.path.join(HERE, n), "rb") as f:
            h.update(f.read())
    return h.hexdigest()


def packages_ready():
    try:
        with open(os.path.join(HERE, "packages.ok")) as f:
            return f.read() == packages_key() and os.path.exists(PY)
    except OSError:
        return False


def packages(wheels):
    show("packages", 0, "正在准备运行环境")
    if run([sys.executable, "-I", "-m", "venv", VENV])[0]:
        raise Stop("运行环境建不起来，可能是杀毒软件拦住了。放行后点“重试”。")
    pip = [PY, "-m", "pip", "install", "--no-deps", "--no-input", "--disable-pip-version-check", "--progress-bar", "off"]
    req = os.path.join(HERE, "requirements.txt")
    with open(req, encoding="utf-8") as f:
        count = len(re.findall(r"^[A-Za-z0-9].*==", f.read(), re.M))
    seen = [0]

    def line(s):
        if s.startswith(("Collecting ", "Requirement already satisfied")):
            seen[0] += 1
            show("packages", 0.02 + 0.4 * min(seen[0] / count, 1), "正在安装程序组件", f"{min(seen[0], count)} / {count}")
        elif s.startswith("Installing collected"):
            show("packages", 0.45, "正在安装程序组件", "正在写入文件")
    ways = [dict()] + ([dict(NO_PROXY="*")] if urllib.request.getproxies() else [])
    for index, env in [(i, w) for i in INDEXES for w in ways]:
        seen[0] = 0
        if run(pip + ["--require-hashes", "--only-binary", ":all:", "--timeout", "30", "--retries", "3", "-i", index, "-r", req], line, **env)[0] == 0:
            break
    else:
        raise Stop("程序组件没有下载完。检查网络后点“重试”。")
    own = os.path.join(HERE, "wheels")
    with Ticker("packages", "正在安装 PyTorch（比较大，要几分钟）", 0.5, 1, 180):
        code, _ = run(pip + ["--no-index"] + [os.path.join(own, n) for n in os.listdir(own) if n.endswith(".whl")] + wheels)
    if code:
        raise Stop("PyTorch 没有装上，可能是硬盘空间不够，或者被杀毒软件拦住了。处理后点“重试”。")
    with open(os.path.join(HERE, "packages.ok"), "w") as f:
        f.write(packages_key())
    for w in wheels:
        os.remove(w)
    shutil.rmtree(os.path.join(HERE, "pip-cache"), ignore_errors=True)


# ---------- self-test ----------

def self_test():
    title = "正在试转一小段录音，确认能用"
    with Ticker("test", title, 0, 1, 120):
        code, out = run([PY, "-c", "import torch\nassert torch.cuda.is_available(), 'no cuda'\n"
                                   "x = torch.ones(64, 64, device='cuda', dtype=torch.bfloat16)\nprint('GPU ok', torch.cuda.get_device_name(0), float((x @ x).sum()))"])
        if code:
            raise Stop("显卡用不起来。请到 NVIDIA 官网把显卡驱动更新到最新，重启电脑后点“重试”。")
        tmp = os.path.join(ROOT, "work", "selftest")
        os.makedirs(tmp, exist_ok=True)
        job = os.path.join(tmp, "job.json")
        with open(job, "w", encoding="utf-8") as f:
            json.dump(dict(files=[os.path.join(HERE, "sample.wav")], course="", terms="", language="Chinese", srt=True, math=False, outdir=tmp), f)
        _, out = run([PY, "-u", os.path.join(ROOT, "app", "engine.py"), job])
    msgs = [json.loads(s[2:]) for s in out if s.startswith("@@")]
    end = next((m for m in msgs if m["type"] in ("done", "error")), {})
    if end.get("work"):
        shutil.rmtree(end["work"], ignore_errors=True)
    shutil.rmtree(tmp, ignore_errors=True)
    log("self-test:", json.dumps(end, ensure_ascii=False))
    if end.get("type") == "error":
        raise Stop("试转没有成功：" + end["message"])
    if end.get("chars", 0) < 40:
        raise Stop("试转没有成功，请把安装文件夹里的 install.log 发给给你安装包的人看看。")


# ---------- shortcuts, command, uninstall entry ----------

def finish():
    show("finish", 0, "正在创建快捷方式")
    lnk = os.path.join(HERE, "new.lnk")
    code, _ = powershell(
        f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut({quoted(lnk)});"
        f"$s.TargetPath={quoted(os.path.join(VENV, 'Scripts', 'pythonw.exe'))};"
        f"$s.Arguments={quoted(chr(34) + os.path.join(ROOT, 'app', 'main.py') + chr(34))};"
        f"$s.WorkingDirectory={quoted(os.path.join(ROOT, 'app'))};$s.IconLocation={quoted(os.path.join(ROOT, 'app', 'ui', 'app.ico') + ',0')};"
        "$s.Description='把课堂视频里的讲话转成文字稿和字幕';$s.Save();"
        f"foreach($d in 'Desktop','Programs'){{Copy-Item -LiteralPath {quoted(lnk)} -Destination (Join-Path ([Environment]::GetFolderPath($d)) {quoted(TITLE + '.lnk')}) -Force}};"
        f"Remove-Item -LiteralPath {quoted(lnk)}")
    if code:
        raise Stop("程序已经装好，但快捷方式没有建成，可能是杀毒软件拦住了。放行后点“重试”。")
    if run([PY, os.path.join(HERE, "install_command.py")])[0]:
        log("the transcribe command was not installed")  # only a convenience
    un = os.path.join(HERE, "uninstall.ps1")
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"Software\Microsoft\Windows\CurrentVersion\Uninstall\{APP_ID}") as k:
        for name, value in (("DisplayName", TITLE), ("DisplayVersion", VERSION), ("InstallLocation", ROOT),
                            ("DisplayIcon", os.path.join(ROOT, "app", "ui", "app.ico")),
                            ("UninstallString", f'powershell -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "{un}"')):
            winreg.SetValueEx(k, name, 0, winreg.REG_SZ, value)
        for name, value in (("NoModify", 1), ("NoRepair", 1), ("EstimatedSize", 11 << 20)):
            winreg.SetValueEx(k, name, 0, winreg.REG_DWORD, value)


def main():
    log("==== setup", VERSION, sys.version.split()[0], "windows", sys.getwindowsversion().build)
    try:
        with open(os.path.join(HERE, "downloads.json"), encoding="utf-8") as f:
            items = [Item(d) for d in json.load(f)]
        wheels = [x for x in items if x.path.endswith(".whl")]
        ready = packages_ready()
        download([x for x in items if not (ready and x in wheels)])
        components()
        if not ready:
            packages([x.path for x in wheels])
        self_test()
        finish()
        log("finished")
        emit(done=True)
        return 0
    except Stop as e:
        log("stopped:", e)
        emit(error=str(e))
    except Exception as e:
        import traceback
        log(traceback.format_exc())
        emit(error="硬盘空间不够了。腾出一些空间后点“重试”。" if getattr(e, "errno", None) == errno.ENOSPC
             else f"出现意外错误：{type(e).__name__}: {e}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
