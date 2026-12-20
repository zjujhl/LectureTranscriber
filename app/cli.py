"""Command line for 课堂视频转文字. Shares courses, settings and history with the window.

Results go to stdout, progress and messages to stderr, so the output can be piped.
Exit code: 0 all done, 1 something failed, 2 wrong usage, 130 stopped with Ctrl+C.
"""
import argparse
import ctypes
import glob
import json
import os
import queue
import re
import subprocess
import sys
import threading
import unicodedata

import config as C

SPLIT = r"[、,，;；\n]+"

HELP = """课堂视频转文字

用法
  transcribe 视频.mp4                     转写一个视频，文字稿和字幕放在视频旁边
  transcribe 第1节.mp4 第2节.mp4          依次转写多个
  transcribe D:\\课程录像                  转写这个文件夹里的所有视频（不含子文件夹）
  transcribe *.mp4 -c 线代                指定课程，可以简写
  transcribe -c 概率论 -t 期望、方差 --save   新建一门课并存下术语

转写选项
  -c, --course 课程     课程名，决定用哪一套术语；不写就用上次选的
  -t, --terms  词语     这次额外加的术语，用顿号或逗号隔开
      --save            把 -t 的词语存进 -c 的课程，以后窗口和命令都能用
  -l, --lang   语言     zh 中文（默认，可夹英文），en 英文，auto 自动判断
  -o, --out    文件夹   把结果放到别的文件夹
      --no-srt          不生成字幕
      --no-math         不把“西塔”“派”写成 θ、π
      --skip-done       跳过旁边已经有文字稿的视频

输出选项
  -v, --live            显示实时识别出的文字
      --print           完成后把全文输出到终端
      --open            完成后打开文字稿
      --notify          全部完成后弹出系统通知
  -q, --quiet           不显示进度
      --json            用 JSON 输出结果，方便其他程序调用

其他
      --courses         列出课程和术语
      --history         列出最近转过的视频
      --gui             打开窗口
  -h, --help            显示这份说明

按 Ctrl+C 可以停止，已识别的部分会保留，再次运行同样的命令会接着做。
"""


def say(text=""):
    print(text, file=sys.stderr, flush=True)


def width(s):
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in s)


def cut(s, n):
    out = ""
    for c in s:
        if width(out + c) > n - 1:
            return out + "…"
        out += c
    return out


def span(sec):
    m = round(sec / 60)
    return f"{round(sec)} 秒" if sec < 60 else f"{m} 分钟" if m < 60 else f"{m//60} 小时 {m%60} 分"


class Progress:
    """One line that keeps rewriting itself; plain stage lines when not on a terminal."""

    def __init__(self, quiet):
        self.quiet, self.tty, self.stage, self.shown = quiet, sys.stderr.isatty(), None, 0

    def clear(self):
        if self.shown:
            sys.stderr.write("\r" + " " * self.shown + "\r")
            sys.stderr.flush()
            self.shown = 0

    def update(self, m):
        if self.quiet:
            return
        key = (m["file"], m["stage"])
        if not self.tty:
            if key != self.stage:
                self.stage = key
                say(f"[{m['file']}/{m['files']}] {m['name']}：{m['stage']}")
            return
        left = ""
        if m["frac"] > 0.2:
            sec = m["elapsed"] / m["frac"] * (1 - m["frac"])
            left = "  不到 1 分钟" if sec < 50 else f"  约剩 {span(max(60, sec))}"
        n = round(m["frac"] * 24)
        head = f"[{m['file']}/{m['files']}] " if m["files"] > 1 else ""
        tail = f"  {'█' * n}{'░' * (24 - n)} {m['frac']:4.0%}  {m['stage']}{left}"
        try:
            cols = os.get_terminal_size(sys.stderr.fileno()).columns
        except OSError:
            cols = 100
        line = head + cut(m["name"], max(8, cols - width(tail) - width(head) - 2)) + tail
        self.clear()
        sys.stderr.write(line)
        sys.stderr.flush()
        self.shown = width(line)

    def note(self, text):
        self.clear()
        if not self.quiet:
            say(text)


def find_files(args):
    files, missing = [], []
    for a in args:
        if os.path.isdir(a):
            hit = sorted(os.path.join(a, n) for n in os.listdir(a) if n.lower().endswith(C.MEDIA))
        elif os.path.isfile(a):
            hit = [a]
        else:
            hit = sorted(p for p in glob.glob(a) if os.path.isfile(p) and p.lower().endswith(C.MEDIA))
        if not hit:
            missing.append(a)
        for p in hit:
            p = os.path.abspath(p)
            if p not in files:
                files.append(p)
    return files, missing


def find_course(name, courses):
    """Exact name, or a short form such as 线代 that fits only one course."""
    if name in courses:
        return name

    def fits(c):
        it = iter(c)
        return all(ch in it for ch in name)
    hit = [c for c in courses if fits(c)]
    return hit[0] if len(hit) == 1 else name


class Parser(argparse.ArgumentParser):
    def error(self, message):
        flag = (re.search(r"(-\w)/--\w+", message) or re.search(r"()--\w[\w-]*", message) or [""])[0]
        if "unrecognized" in message:
            message = "不认识的选项：" + message.split(":", 1)[1].strip()
        elif "expected one argument" in message:
            message = f"{flag} 后面要跟内容"
        elif "invalid choice" in message:
            message = f"{flag} 只能是 zh、en 或 auto"
        say(f"{message}\n用 transcribe -h 查看说明")
        sys.exit(2)

    def format_help(self):
        return HELP


def repair(argv):
    """"D:\\some folder\\" reaches us as  D:\\some folder" -c x  in one piece; a quote is never part of a path."""
    out = []
    for a in argv:
        head, quote, rest = a.partition('"')
        out.append(head)
        if quote:
            out += rest.replace('"', " ").split()
    return out


def stdout_encoding():
    """When piped, speak the code page the calling shell reads with."""
    if os.environ.get("PYTHONIOENCODING") or os.environ.get("PYTHONUTF8") == "1":
        return None
    cp = ctypes.windll.kernel32.GetConsoleOutputCP()
    return "utf-8" if cp == 65001 or os.environ.get("MSYSTEM") else f"cp{cp}" if cp else None


def window_open():
    ctypes.windll.user32.FindWindowW.restype = ctypes.c_void_p
    return bool(ctypes.windll.user32.FindWindowW(None, "课堂视频转文字"))


def split(words):
    return list(dict.fromkeys(x.strip() for x in re.split(SPLIT, words) if x.strip()))


def save_terms(cfg, course, words):
    if window_open():
        say("请先关闭“课堂视频转文字”窗口再保存，免得互相覆盖")
        return 1
    old = C.all_terms(cfg).get(course, "")
    have = split(old)
    new = [x for x in split(words) if x not in have]
    terms = "、".join(have + new) if new else old
    if terms != C.PRESETS.get(course):
        cfg.setdefault("terms", {})[course] = terms
    C.save(C.SETTINGS, cfg)
    say(f"已保存：{course}，新增 {len(new)} 个术语，共 {len(have) + len(new)} 个")
    return 0


def lines_of(proc):
    """Engine output through a thread, so that Ctrl+C works at once even while the engine is silent."""
    q = queue.Queue()

    def pump():
        for raw in proc.stdout:
            q.put(raw.decode("utf-8", "replace").rstrip())
        q.put(None)
    threading.Thread(target=pump, daemon=True).start()
    while True:
        try:
            line = q.get(timeout=0.2)
        except queue.Empty:
            continue
        if line is None:
            return
        yield line


def arguments(argv):
    p = Parser(prog="transcribe", allow_abbrev=False)
    p.add_argument("files", nargs="*")
    p.add_argument("-c", "--course")
    p.add_argument("-t", "--terms", default="")
    p.add_argument("-l", "--lang", choices=("zh", "en", "auto"), default="zh")
    p.add_argument("-o", "--out")
    for f in ("--no-srt", "--no-math", "--skip-done", "--print", "--open", "--notify", "--json", "--save", "--courses", "--history", "--gui"):
        p.add_argument(f, action="store_true")
    p.add_argument("-v", "--live", action="store_true")
    p.add_argument("-q", "--quiet", action="store_true")
    return p.parse_args(argv)


def show_courses(cfg, as_json):
    terms = C.all_terms(cfg)
    if as_json:
        print(json.dumps(terms))
        return
    now = cfg.get("course") or "微积分"
    for c, t in terms.items():
        print(f"{c}{'（当前）' if c == now else ''}\n  {t or '还没有术语'}")


def show_history(as_json):
    h = C.load(C.HISTORY, [])[:20]
    if as_json:
        print(json.dumps(h))
        return
    if not h:
        print("还没有转过视频")
    for x in h:
        gone = "" if os.path.exists(x["docx"]) else "（文字稿已移动或删除）"
        print(f"{x['date'].replace('T', ' ')}  {x['name']}  {x['course']}  {span(x['duration'])}\n  {x['docx']}{gone}")


def main(argv=None):
    try:
        return run(argv)
    except KeyboardInterrupt:  # before or after the transcription itself
        return 130


def run(argv):
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(errors="replace", encoding=None if s.isatty() else stdout_encoding())
    a = arguments(repair(sys.argv[1:] if argv is None else argv))
    cfg = C.load(C.SETTINGS, {})
    terms = C.all_terms(cfg)
    course = find_course(a.course.strip(), terms) if a.course else cfg.get("course") or "微积分"
    if a.save:
        if not a.course or not a.terms:
            say("--save 要和 -c 课程、-t 词语一起用，例如：transcribe -c 概率论 -t 期望、方差 --save")
            return 2
        r = save_terms(cfg, course, a.terms)
        if r or not a.files:
            return r
        terms, a.terms = C.all_terms(cfg), ""
    if a.courses:
        show_courses(cfg, a.json)
        return 0
    if a.history:
        show_history(a.json)
        return 0
    if a.gui:
        subprocess.Popen([C.PYTHON.replace("python.exe", "pythonw.exe"), os.path.join(C.HERE, "main.py"),
                          *find_files(a.files)[0]], cwd=C.HERE)
        return 0
    if a.files in (["help"], ["帮助"]) and not os.path.exists(a.files[0]):
        print(HELP)
        return 0
    if not a.files:
        print(HELP)
        return 2

    files, missing = find_files(a.files)
    for m in missing:
        say(f"没有找到视频：{m}")
    if a.skip_done:
        there = lambda p: os.path.exists(os.path.join(a.out or os.path.dirname(p), os.path.splitext(os.path.basename(p))[0] + "_文字稿.docx"))
        for p in [p for p in files if there(p)]:
            say(f"已有文字稿，跳过：{os.path.basename(p)}")
        files = [p for p in files if not there(p)]
        if not files and not missing:
            if a.json:
                print("[]")
            return 0
    lost = [dict(name=os.path.basename(m), video=m, error="没有找到视频") for m in missing]
    if not files:
        if a.json:
            print(json.dumps([dict(ok=False, **f) for f in lost]))
        return 2
    if a.out:
        try:
            os.makedirs(a.out, exist_ok=True)
        except OSError:
            say(f"不能用这个文件夹：{a.out}")
            return 2

    words = "、".join(split(terms.get(course, "") + "、" + a.terms))
    job = dict(files=files, course=course, terms=words, language={"zh": "Chinese", "en": "English", "auto": ""}[a.lang],
               srt=not a.no_srt, math=not a.no_math and C.is_math(course), outdir=os.path.abspath(a.out) if a.out else "")
    bar = Progress(a.quiet)
    bar.note(f"课程：{course}" + ("" if words else "（还没有术语，可以用 -t 加上）"))
    if C.on_battery():
        bar.note("现在用的是电池，会慢将近一倍，建议插上电源")

    path = os.path.join(C.DATA, f"job-{os.getpid()}.json")
    C.save(path, job)
    done, failed, told = [], [], set()
    proc = None
    try:
        proc = C.run_engine(path)
        with open(os.path.join(C.DATA, "last_run_cli.log"), "w", encoding="utf-8") as log:
            for line in lines_of(proc):
                if not line.startswith("@@"):
                    log.write(line + "\n")
                    continue
                m = json.loads(line[2:])
                if m["type"] in ("done", "error"):
                    told.add(m["file"])
                if m["type"] == "progress":
                    bar.update(m)
                elif m["type"] == "text" and a.live:
                    bar.clear()
                    say(f"{m['t']}  {m['text']}")
                elif m["type"] == "done":
                    e = C.remember(m, course)
                    done.append(e)
                    bar.note(f"完成：{m['name']}，{m['chars']} 字，用时 {span(m['seconds'])}"
                             + (f"，建议核对 {'、'.join(f['t'] for f in m['flags'][:8])}{' 等' if len(m['flags']) > 8 else ''}" if m["flags"] else ""))
                    if not a.json and not a.print:
                        print("\n".join(m["outputs"]), flush=True)
                    if a.print and not a.json:
                        print(C.transcript_text(e["docx"]), flush=True)
                    if a.open:
                        os.startfile(e["docx"])
                elif m["type"] == "error":
                    failed.append(dict(name=m["name"], video=files[m["file"] - 1], error=m["message"]))
                    bar.clear()
                    say(f"没有转成：{m['name']}，{m['message']}")
        proc.wait()
        left = [p for i, p in enumerate(files, 1) if i not in told]  # the engine broke down during the first of them
        if left:
            failed += [dict(name=os.path.basename(p), video=p, error="还没轮到它，转写程序就意外退出了" if k else "转写程序意外退出")
                       for k, p in enumerate(left)]
            bar.clear()
            say(f"转写程序意外退出，{len(left)} 个视频没有转成：{'、'.join(os.path.basename(p) for p in left)}")
            say(f"再次运行同样的命令并加上 --skip-done 会接着做，详情见 {os.path.join(C.DATA, 'last_run_cli.log')}")
    except KeyboardInterrupt:
        if proc:
            proc.kill()
            proc.wait()
        bar.clear()
        say("已停止，再次运行同样的命令会接着做")
        return 130
    finally:
        if os.path.exists(path):
            os.remove(path)
    if a.json:
        text = lambda e: dict(e, text=C.transcript_text(e["docx"])) if a.print else e
        print(json.dumps([dict(ok=True, **text(e)) for e in done] + [dict(ok=False, **f) for f in failed + lost]))
    if a.notify:
        from main import toast
        bad = len(failed)
        toast("有视频没有转成" if bad else "转写完成",
              f"{len(done)} 个完成，{bad} 个没有转成" if bad else done[0]["name"] if len(done) == 1 else f"{len(done)} 个视频都转好了")
    return 1 if failed or missing else 0


if __name__ == "__main__":
    sys.exit(main())
