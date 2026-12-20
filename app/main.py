"""Window of 课堂视频转文字: a local page (ui/index.html) on top of engine.py."""
import base64
import ctypes
import html
import io
import json
import os
import queue
import subprocess
import sys
import threading

import config as C

TITLE = "课堂视频转文字"
APP_ID = "LectureTranscriber"
ICON = os.path.join(C.HERE, "ui", "app.ico")
NO_WINDOW = subprocess.CREATE_NO_WINDOW


def media_info(path):
    """Length and a small picture from the video."""
    import av
    info = dict(path=path, name=os.path.basename(path), duration=0, thumb="", error="")
    try:
        with av.open(path) as c:
            if not c.streams.audio:
                info["error"] = "这个文件里没有声音"
            info["duration"] = float(c.duration or 0) / av.time_base
            if c.streams.video:
                v = c.streams.video[0]
                v.codec_context.skip_frame = "NONKEY"
                if info["duration"]:
                    c.seek(int(info["duration"] * 0.2 * av.time_base))
                for frame in c.decode(v):
                    im = frame.to_image()
                    im.thumbnail((320, 240))
                    buf = io.BytesIO()
                    im.convert("RGB").save(buf, "JPEG", quality=80)
                    info["thumb"] = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
                    break
    except Exception:
        if not info["duration"]:
            info["error"] = "打不开这个文件，格式可能不支持，或文件已损坏"
    return info


def toast(title, body):
    """Windows notification with this program's own name."""
    import winreg
    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"Software\Classes\AppUserModelId\{APP_ID}") as k:
            winreg.SetValueEx(k, "DisplayName", 0, winreg.REG_SZ, TITLE)
            winreg.SetValueEx(k, "IconUri", 0, winreg.REG_SZ, ICON.replace(".ico", ".png"))
        xml = ("<toast><visual><binding template='ToastGeneric'>"
               f"<text>{html.escape(title)}</text><text>{html.escape(body)}</text></binding></visual></toast>")
        ps = ("[void][Windows.UI.Notifications.ToastNotificationManager,Windows.UI.Notifications,ContentType=WindowsRuntime];"
              "[void][Windows.Data.Xml.Dom.XmlDocument,Windows.Data.Xml.Dom.XmlDocument,ContentType=WindowsRuntime];"
              "$x=New-Object Windows.Data.Xml.Dom.XmlDocument;$x.LoadXml(@'\n" + xml + "\n'@);"
              f"[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{APP_ID}')"
              ".Show([Windows.UI.Notifications.ToastNotification]::new($x))")
        subprocess.Popen(["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand",
                          base64.b64encode(ps.encode("utf-16-le")).decode()], creationflags=NO_WINDOW)
    except OSError:
        pass


class Api:
    """Methods the page may call. Everything starting with _ stays private to Python."""

    def __init__(self, files=()):
        self._first = [os.path.abspath(f) for f in files if os.path.isfile(f)]
        self._window = None
        self._proc = None
        self._stopped = False
        self._quit = False
        self._job = {}
        self._cfg = C.load(C.SETTINGS, {})
        self._out = queue.Queue()
        threading.Thread(target=self._sender, daemon=True).start()

    # ---- page <- python
    def _send(self, **m):
        self._out.put(m)

    def _sender(self):
        while True:
            m = self._out.get()
            while m.get("type") == "progress" and not self._out.empty():  # only the newest progress matters
                n = self._out.get()
                if n.get("type") != "progress":
                    self._push(m)
                m = n
            self._push(m)

    def _push(self, m):
        try:
            self._window.evaluate_js(f"App.on({json.dumps(m)})")
        except Exception:
            pass

    # ---- settings
    def state(self):
        terms = C.all_terms(self._cfg)
        lang = self._cfg.get("language")
        return dict(course=self._cfg.get("course") or "微积分", terms=terms, presets=C.PRESETS,
                    languages=list(C.LANGS), language=lang if lang in C.LANGS else list(C.LANGS)[0],
                    srt=self._cfg.get("srt", True), math=self._cfg.get("math", True),
                    notify=self._cfg.get("notify", True), history=self._history(), battery=C.on_battery(),
                    files=self._first, running=self._proc is not None)

    def save(self, s):
        own = {k: v for k, v in s["terms"].items() if C.PRESETS.get(k) != v}
        self._cfg = dict(course=s["course"], language=s["language"], srt=bool(s["srt"]), math=bool(s["math"]),
                         notify=bool(s["notify"]), terms=own)
        C.save(C.SETTINGS, self._cfg)

    def battery(self):
        return C.on_battery()

    def theme(self, dark):
        """Give the title bar the page's own background (Windows 11)."""
        u = ctypes.windll.user32
        u.FindWindowW.restype = ctypes.c_void_p
        color = ctypes.c_int(0x171915 if dark else 0xF2F6F7)  # 0xBBGGRR
        ctypes.windll.dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(u.FindWindowW(None, TITLE)), 35, ctypes.byref(color), 4)

    # ---- files
    def pick(self):
        import webview
        pat = ";".join("*" + e for e in C.MEDIA)
        r = self._window.create_file_dialog(webview.FileDialog.OPEN, allow_multiple=True,
                                            file_types=(f"视频和音频 ({pat})", "所有文件 (*.*)"))
        return list(r or [])

    def probe(self, path):
        return media_info(path)

    def _dropped(self, e):
        paths = [f.get("pywebviewFullPath") for f in e.get("dataTransfer", {}).get("files", [])]
        self._send(type="dropped", files=[p for p in paths if p and os.path.isfile(p)])

    # ---- transcription
    def start(self, files, s):
        if self._proc:
            return "正在转写中"
        self.save(s)
        self._job = dict(files=files, course=s["course"], terms=s["terms"].get(s["course"], ""),
                         language=C.LANGS.get(s["language"], "Chinese"), srt=bool(s["srt"]),
                         math=bool(s["math"]) and C.is_math(s["course"]))
        job = os.path.join(C.DATA, "job.json")
        C.save(job, self._job)
        self._stopped = False
        self._proc = C.run_engine(job)
        threading.Thread(target=self._reader, args=(self._proc,), daemon=True).start()
        return ""

    def _reader(self, proc):
        done, errors, told = [], [], set()
        with open(C.LOG, "w", encoding="utf-8") as log:
            for raw in proc.stdout:
                line = raw.decode("utf-8", "replace").rstrip()
                if not line.startswith("@@"):
                    log.write(line + "\n")
                    log.flush()
                    continue
                m = json.loads(line[2:])
                if m["type"] in ("done", "error"):
                    told.add(m["file"])
                if m["type"] == "done":
                    m["entry"] = dict(C.remember(m, self._job.get("course", "")), exists=True)
                    done.append(m)
                elif m["type"] == "error":
                    errors.append(m)
                    log.write(line + "\n")
                self._send(**m)
        proc.wait()
        # videos without any result: the engine broke down during the first of them
        left = [] if self._stopped else [i for i in range(1, len(self._job["files"]) + 1) if i not in told]
        self._proc = None
        if self._quit:
            return
        self._send(type="exit", stopped=self._stopped, left=left)
        if not self._stopped and self._cfg.get("notify", True) and not self._focused():
            if done and not errors and not left:
                toast("转写完成", done[0]["name"] if len(done) == 1 else f"{len(done)} 个视频都转好了")
            else:
                toast("有视频没有转成", "打开窗口看看原因")

    def stop(self):
        if self._proc:
            self._stopped = True
            self._proc.kill()

    def _focused(self):
        u = ctypes.windll.user32
        pid = ctypes.c_ulong()
        u.GetWindowThreadProcessId(ctypes.c_void_p(u.GetForegroundWindow()), ctypes.byref(pid))
        return pid.value == os.getpid()

    # ---- results
    def _history(self):
        h = C.load(C.HISTORY, [])
        return [dict(x, exists=os.path.exists(x["docx"])) for x in h]

    def history(self):
        return self._history()

    def forget(self, id):
        C.save(C.HISTORY, [x for x in C.load(C.HISTORY, []) if x["id"] != id])
        return self._history()

    def open(self, path):
        if not os.path.exists(path):
            return "找不到这个文件，可能已经移动或删除"
        os.startfile(path)
        return ""

    def reveal(self, path):
        if not os.path.exists(path):
            folder = os.path.dirname(path)
            if not os.path.isdir(folder):
                return "找不到这个文件夹，可能已经移动或删除"
            os.startfile(folder)
            return ""
        subprocess.Popen(f'explorer /select,"{path}"')
        return ""

    def copy(self, path):
        if not os.path.exists(path):
            return "找不到文字稿，可能已经移动或删除"
        try:
            text = C.transcript_text(path)
        except Exception:
            return "读不出文字稿，请先关闭正在编辑它的程序再试"
        subprocess.run(["clip"], input=text.encode("utf-16"), creationflags=NO_WINDOW, check=False)
        return ""

    def open_log(self):
        return self.open(C.LOG)

    # ---- closing
    def _closing(self):
        if self._proc and not self._quit:
            self._send(type="ask_close")
            return False
        return True

    def quit(self):
        self._quit = True
        if self._proc:
            self._proc.kill()
        self._window.destroy()


def already_open():
    """Bring the running window forward instead of opening a second one."""
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateMutexW(None, False, "Local\\" + APP_ID)
    if ctypes.get_last_error() != 183:
        return False
    u = ctypes.windll.user32
    u.FindWindowW.restype = ctypes.c_void_p
    w = u.FindWindowW(None, TITLE)
    if w:
        u.ShowWindow(ctypes.c_void_p(w), 9)
        u.SetForegroundWindow(ctypes.c_void_p(w))
    return bool(w)


def build(files=(), **kw):
    import webview
    from webview.dom import DOMEventHandler
    api = Api(files)
    with open(os.path.join(C.HERE, "ui", "index.html"), encoding="utf-8") as f:
        page = f.read()
    w = webview.create_window(TITLE, html=page, js_api=api, width=880, height=720, min_size=(640, 560),
                              background_color="#F7F6F2", text_select=True, **kw)
    api._window = w
    w.events.closing += api._closing

    def loaded():
        w.dom.document.events.drop += DOMEventHandler(api._dropped, True, True)
    w.events.loaded += loaded
    return webview, w, api


def main():
    files = sys.argv[1:]
    if already_open() and not files:
        return
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    webview, _, _ = build(files)
    webview.start(icon=ICON, localization={"global.quitConfirmation": "要退出吗？"})


if __name__ == "__main__":
    main()
