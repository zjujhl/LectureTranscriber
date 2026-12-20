"""Checks install.py without a full installation: small downloads only, nothing outside the given test folder is changed.

    <test folder>\\python\\python.exe -I -X utf8 check_install.py <test folder> [<installed copy for the self-test> [quick]]
"""
import hashlib, http.server, json, os, re, shutil, subprocess, sys, threading, time, winreg
T = os.path.abspath(sys.argv[1])
sys.path.insert(0, os.path.join(T, "setup"))
import install as I

bad, shown = [], []
I.emit = lambda **m: shown.append(m)
assert I.ROOT == T


def ok(name, v, extra=""):
    print(("PASS " if v else "FAIL ") + name + (f"  [{extra}]" if extra != "" else ""), flush=True)
    if not v:
        bad.append(name)


def stops(f, *a):
    try:
        f(*a)
    except I.Stop as e:
        return str(e)
    return ""


# ---------------------------------------------------------------- downloads from a local server that misbehaves
data = os.urandom(45 * (1 << 20) + 12345)
sha = hashlib.sha256(data).hexdigest()
hits = {}


class Server(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def do_GET(self):
        kind = self.path.strip("/").split("/")[0]
        hits[kind] = hits.get(kind, 0) + 1
        if kind == "gone":
            self.send_error(404)
            return
        a, b = (int(x) for x in re.match(r"bytes=(\d+)-(\d+)", self.headers["Range"]).groups())
        b = min(b, len(data) - 1)
        part = data[a:b + 1]
        if kind == "wrong":
            part = bytes(len(part))
        self.send_response(206)
        self.send_header("Content-Range", f"bytes {a}-{b}/{len(data) + (kind == 'other')}")
        self.send_header("Content-Length", str(len(part)))
        self.end_headers()
        if kind == "drops" and len(part) > 1 << 20:  # breaks off in the middle of every chunk
            self.wfile.write(part[:len(part) // 3])
            self.close_connection = True
            return
        try:
            self.wfile.write(part)
        except OSError:
            pass


srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Server)
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{srv.server_port}/"


def item(*kinds, sha=sha):
    p = os.path.join(T, "dl", "file.bin")
    shutil.rmtree(os.path.dirname(p), ignore_errors=True)
    return I.Item(dict(path="dl/file.bin", size=len(data), sha256=sha, urls=[base + k + "/f" for k in kinds]))


def same(it):
    with open(it.path, "rb") as f:
        return f.read() == data


it = item("good")
I.download([it])
ok("download", same(it) and os.listdir(os.path.dirname(it.path)) == ["file.bin"])
it = item("gone", "drops", "other")
I.download([it])
ok("dead and wrong sources are skipped, broken connections continue", same(it), hits)
n = hits["drops"]
I.download([it])
ok("a finished file is not downloaded again", hits["drops"] == n)
it = item("good", "wrong")
I.download([it])
ok("wrong content from a mirror is found and replaced from the first address", same(it))
ok("content that is always wrong is refused", "校验不通过" in stops(I.download, [item("wrong")]) and not os.path.exists(it.path))
ok("no server at all gives a clear message", "连不上" in stops(I.download, [item("gone")]))
it = item("good")  # continue after a break: chunks 0 to 3 are there
os.makedirs(os.path.dirname(it.path))
with open(it.part, "wb") as f:
    f.write(data[:4 * I.CHUNK])
    f.truncate(len(data))
with open(it.state, "w") as f:
    json.dump([0, 1, 2, 3], f)
hits.clear()
I.download([it])
ok("a stopped download continues", same(it) and hits["good"] <= 4, hits)
ok("progress only moves forward and stays in its part", all(0 <= m["frac"] <= 0.8 for m in shown))
srv.shutdown()
shutil.rmtree(os.path.join(T, "dl"))

# ---------------------------------------------------------------- the real addresses
with open(os.path.join(T, "setup", "downloads.json"), encoding="utf-8") as f:
    real = [I.Item(d) for d in json.load(f)]
for x in real:
    x.sources = [I.Source(u, I.openers()[0]) for u in x.urls]
    for s in x.sources:
        s.probe(x.size)
    ok("real addresses: " + os.path.basename(x.path), sum(s.speed > 0 for s in x.sources) >= 1, " ".join(f"{s.url.split('/')[2]}={s.speed / 1e6:.1f}MB/s" for s in x.sources))
small = [x for x in real if "torchaudio" in x.path]
I.download(small)
ok("a real file downloads and passes its checksum", small[0].ready())
os.remove(small[0].path)

# ---------------------------------------------------------------- Windows components, environment, packages
ok("VC++ runtime is recognised", I.dll_version("msvcp140.dll") >= (14, 30), I.dll_version("msvcp140.dll"))
ok("a missing DLL is recognised", I.dll_version("no-such-file.dll") == (0, 0))
ok("WebView2 is recognised", I.has_webview())
ok("the bundled Python makes an environment", I.run([sys.executable, "-I", "-m", "venv", I.VENV])[0] == 0 and os.path.exists(I.PY))
code, out = I.run([I.PY, "-c", "import sys,ssl,sqlite3,ctypes,lzma,bz2;print(sys.version.split()[0],sys.prefix)"])
ok("the environment works", code == 0 and T.lower() in out[-1].lower(), out[-1])
own = [os.path.join(T, "setup", "wheels", n) for n in os.listdir(os.path.join(T, "setup", "wheels"))]
code, out = I.run([I.PY, "-m", "pip", "install", "--no-deps", "--no-input", "--disable-pip-version-check", "--no-index"] + own)
ok("the two bundled packages install", code == 0 and len(own) == 2, out[-1])
t, quick = time.time(), len(sys.argv) > 3  # quick: without asking the mirror for all packages
code, out = (0, ["Would install " + "x " * 99]) if quick else I.run([I.PY, "-m", "pip", "install", "--dry-run", "--no-deps", "--no-input", "--disable-pip-version-check", "--progress-bar", "off", "--require-hashes",
                   "--only-binary", ":all:", "-i", I.INDEXES[0], "-r", os.path.join(T, "setup", "requirements.txt")])
got = next((s for s in out if s.startswith("Would install")), "")
ok("all packages are on the mirror with the right checksums", code == 0 and len(got.split()) - 2 == 99, f"{len(got.split()) - 2} packages, {time.time() - t:.0f}s" if got else out[-3:])

# ---------------------------------------------------------------- shortcuts and uninstall entry, redirected into the test folder
fake = os.path.join(T, "fake")
for d in ("Desktop", "Programs"):
    os.makedirs(os.path.join(fake, d))
ps, reg, real_run = I.powershell, r"Software\LectureTranscriberInstallerTest", I.run
I.powershell = lambda s: ps(s.replace("([Environment]::GetFolderPath($d))", f"(Join-Path '{fake}' $d)"))
I.run = lambda cmd, *a, **k: (0, []) if cmd[-1].endswith("install_command.py") else real_run(cmd, *a, **k)
create = winreg.CreateKey
I.winreg.CreateKey = lambda hive, path: create(hive, reg)
I.finish()
I.winreg.CreateKey, I.run, I.powershell = create, real_run, ps
links = [os.path.join(fake, d, I.TITLE + ".lnk") for d in ("Desktop", "Programs")]
_, out = I.powershell(f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut({I.quoted(links[0])});$s.TargetPath;$s.Arguments;$s.WorkingDirectory;$s.IconLocation")
ok("shortcuts", all(map(os.path.exists, links)) and out[0].lower() == os.path.join(I.VENV, "Scripts", "pythonw.exe").lower()
   and out[1] == f'"{os.path.join(T, "app", "main.py")}"' and out[3].endswith("app.ico,0"), out)
with winreg.OpenKey(winreg.HKEY_CURRENT_USER, reg) as k:
    ok("uninstall entry", winreg.QueryValueEx(k, "DisplayName")[0] == I.TITLE and "uninstall.ps1" in winreg.QueryValueEx(k, "UninstallString")[0])
winreg.DeleteKey(winreg.HKEY_CURRENT_USER, reg)

# ---------------------------------------------------------------- self-test with the installed copy
if len(sys.argv) > 2:
    log = os.path.join(T, "install.log")
    I.log = lambda *w: open(log, "a", encoding="utf-8").write(" ".join(map(str, w)) + "\n")
    I.ROOT, I.PY = sys.argv[2], os.path.join(sys.argv[2], ".venv", "Scripts", "python.exe")
    t, before = time.time(), os.listdir(os.path.join(sys.argv[2], "work"))
    msg = stops(I.self_test)
    ok("self-test with a real transcription", msg == "", msg or f"{time.time() - t:.0f}s")
    ok("the self-test leaves nothing behind", os.listdir(os.path.join(sys.argv[2], "work")) == before)

print("RESULT:", "all passed" if not bad else f"{len(bad)} failed: {bad}", flush=True)
os._exit(bool(bad))
