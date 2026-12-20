"""Courses, settings and history shared by the window."""
import ctypes
import datetime
import json
import os
import re
import subprocess
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
DATA = os.path.join(ROOT, "data")
SETTINGS = os.path.join(DATA, "settings.json")
HISTORY = os.path.join(DATA, "history.json")
LOG = os.path.join(DATA, "last_run.log")
PYTHON = os.path.join(ROOT, ".venv", "Scripts", "python.exe")
MEDIA = ('.mp4', '.mkv', '.mov', '.avi', '.flv', '.wmv', '.ts', '.m4v', '.webm', '.mpg', '.mpeg', '.mp3', '.m4a',
 '.wav', '.aac', '.flac', '.wma', '.ogg')
LANGS = {'中文（可夹英文）': 'Chinese', '英文': 'English', '自动判断': ''}
PRESETS = {
    "微积分": "闭区间、开区间、f(x)、θ、π、φ(t)、ψ(t)、Δx、Δt、dx、dV、dS、cos 2θ、四分之 π、x 的平方、原点 O、微元、体"
        "积微元、面积微元、弧微分、极坐标、参数方程、双纽线、心形线、星形线、摆线、旋转体、截面积、矩形、扇形、曲边梯形、弧长、积分变量、被积函数、极"
        "限、连续、导数、微分、定积分、不定积分、换元法、分部积分、洛必达法则、泰勒公式、中值定理、收敛、发散、级数、偏导数、梯度、二重积分",
    "线性代数": "矩阵、行列式、初等变换、秩、向量组、线性相关、线性无关、极大无关组、基、维数、解空间、齐次、非齐次、通解、特解、特征值 λ、特征向量、相似、"
        "对角化、正交矩阵、施密特正交化、实对称矩阵、二次型、正定、合同、A 的转置、A 的逆",
}
# courses whose text gets θ, π and interval names written as symbols
MATH = ('微积分', '线性代数', '数学', '高数', '概率', '统计', '物理', '几何', '分析', '代数')


def load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save(path, obj):
    os.makedirs(DATA, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def all_terms(cfg):
    return {**PRESETS, **cfg.get("terms", {})}


def is_math(course):
    return any(k in course for k in MATH)


def run_engine(job):
    """Start engine.py on a job file. It dies with this process, however this process ends."""
    p = subprocess.Popen([PYTHON, "-X", "utf8", "-u", os.path.join(HERE, "engine.py"), job], stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd=HERE, creationflags=subprocess.CREATE_NO_WINDOW)
    k = ctypes.WinDLL("kernel32")
    k.CreateJobObjectW.restype = ctypes.c_void_p
    limits = (ctypes.c_byte * 144)()  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
    ctypes.c_uint32.from_buffer(limits, 16).value = 0x2000  # KILL_ON_JOB_CLOSE
    handle = ctypes.c_void_p(k.CreateJobObjectW(None, None))
    k.SetInformationJobObject(handle, 9, ctypes.byref(limits), 144)
    k.AssignProcessToJobObject(handle, ctypes.c_void_p(int(p._handle)))
    p.job = handle  # closed by Windows when this process goes away
    return p


def remember(m, course):
    """Add a finished transcription (the engine's "done" message) to the history."""
    e = dict(id=uuid.uuid4().hex, name=m["name"], video=m["video"], course=course,
             docx=next((p for p in m["outputs"] if p.endswith(".docx")), ""),
             srt=next((p for p in m["outputs"] if p.endswith(".srt")), ""),
             duration=m["duration"], seconds=m["seconds"], chars=m["chars"], flags=m["flags"],
             date=datetime.datetime.now().isoformat(timespec="minutes"))
    save(HISTORY, [e] + load(HISTORY, []))
    return e


def on_battery():
    class Power(ctypes.Structure):
        _fields_ = [("ac", ctypes.c_ubyte), ("flag", ctypes.c_ubyte), ("pct", ctypes.c_ubyte), ("r", ctypes.c_ubyte),
                    ("life", ctypes.c_ulong), ("full", ctypes.c_ulong)]
    p = Power()
    return bool(ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(p))) and p.ac == 0


def transcript_text(docx):
    """The body of a transcript without the time marks, as it is in the file now."""
    from docx import Document
    out = []
    for p in Document(docx).paragraphs:
        m = re.match(r"\[\d\d:\d\d:\d\d\]\s*(.*)", p.text, re.S)
        if m and m.group(1).strip():
            out.append(m.group(1).strip())
    return "\n\n".join(out)
