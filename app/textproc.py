"""Text side of the pipeline: timing units, sentences, paragraphs, subtitle cues, symbol clean-up."""
import re
import unicodedata

END = "。？！?!"
PUNCT = "，。？！；：、,?!;:…"
QUIET = 14  # dB below the usual speech level: side talk, not the lecturer at the microphone
UNIT = re.compile(r"[A-Za-z0-9θπαβγδελμξρσφψωΔΣ]+(?:[.'][A-Za-z0-9]+)*|\s+|.", re.S)


def kept(ch):
    """Same characters the aligner keeps: letters, digits, apostrophe."""
    return ch == "'" or unicodedata.category(ch)[0] in "LN"


def timed_units(text, tokens, seg_start, seg_end):
    """Attach times to the pieces of `text`. tokens = [(token, start, end)] relative to the segment."""
    n = sum(kept(c) for c in text)
    if not n:
        return []
    times = []
    for tok, s, e in tokens:
        k = sum(kept(c) for c in tok)
        for j in range(k):
            times.append((s + (e - s) * j / k, s + (e - s) * (j + 1) / k))
    dur = seg_end - seg_start
    if len(times) != n:  # aligner disagrees with the text: spread evenly
        times = [(dur * i / n, dur * (i + 1) / n) for i in range(n)]
    units, i, last = [], 0, times[0][0]
    for m in UNIT.finditer(text):
        u = m.group()
        k = sum(kept(c) for c in u)
        if k:
            s, e = times[i][0], times[i + k - 1][1]
            i += k
            s = max(s, last)
            e = max(e, s)
            last = e
        else:
            s = e = last
        units.append([u, seg_start + min(s, dur), seg_start + min(e, dur)])
    return units


def join_segments(segments):
    """segments: [dict(start, end, units, flag)] -> one list of units [text, start, end, loudness, flag]."""
    out = []
    for seg in segments:
        u = [x for x in seg["units"]]
        if not u:
            continue
        if out:
            prev = next((x for x in reversed(out) if x[0].strip()), None)
            gap = u[0][1] - prev[2]
            if prev[0] == "。" and gap < 0.7:
                prev[0] = "，"
            elif prev[0] not in PUNCT and gap >= 3:
                out.append(["。", prev[2], prev[2], prev[3], prev[4]])
            elif prev[0][-1].isascii() and prev[0][-1].isalnum() and u[0][0][0].isascii():
                out.append([" ", prev[2], prev[2], prev[3], prev[4]])
        out += [x + [seg.get("flag", "")] for x in u]
    return out


def sentences(units):
    res, cur = [], []
    for u in units:
        cur.append(u)
        if u[0] in END:
            res.append(cur)
            cur = []
    if any(x[0].strip() for x in cur):
        res.append(cur)
    words = [x[3] for x in units if x[3] is not None]
    ref = sorted(words)[len(words) // 2] if words else 0
    out = []
    for s in res:
        w = sorted(x[3] for x in s if x[3] is not None)
        out.append(dict(start=s[0][1], end=s[-1][2], text="".join(x[0] for x in s).strip(),
                        flag=next((x[4] for x in s if x[4]), ""),
                        quiet=bool(w) and w[int(len(w) * 0.7)] < ref - QUIET))
    return out


def paragraphs(sents, soft=60, hard=300, pause=2.5, long_pause=60):
    """Group sentences; a paragraph ends at a clear pause or when it gets long."""
    out, cur = [], []
    size = 0
    for s in sents:
        if cur:
            gap = s["start"] - cur[-1]["end"]
            if gap >= 15 or (gap >= pause and size >= soft) or size >= hard or s["quiet"] != cur[-1]["quiet"]:
                out.append(cur)
                cur, size = [], 0
                if gap >= long_pause:
                    out.append(dict(pause=gap, start=s["start"] - gap))
        cur.append(s)
        size += len(s["text"])
    if cur:
        out.append(cur)
    return out


def cues(units, limit=24, gap=0.9):
    """Subtitle lines: break at punctuation and pauses, never inside a word."""
    out, cur, prev_open = [], [], [False]

    def size(x):
        return sum(1 if ord(c) > 255 else 0.5 for u in x for c in u[0])

    def flush(k=None):
        nonlocal cur
        part, rest = (cur, []) if k is None else (cur[:k], cur[k:])
        t = "".join(u[0] for u in part).strip().strip("，。；：、,;: ")
        real = [u for u in part if any(kept(c) for c in u[0])]
        if t and real:
            s, e = real[0][1], real[-1][2]
            if out and (e - s < 0.5 or len(t) <= 2) and s - out[-1][1] < 0.4 and size(part) + len(out[-1][2]) <= limit + 4:
                out[-1][1] = e
                out[-1][2] += ("" if prev_open[0] else "，") + t
            else:
                out.append([s, e, t])
            prev_open[0] = part[-1][0] not in PUNCT
        cur = rest

    for u in units:
        if cur and any(kept(c) for c in u[0]):
            if u[1] - cur[-1][2] >= gap:
                flush()
        cur.append(u)
        if u[0] in END or (u[0] in PUNCT and size(cur) >= 8):
            flush()
        elif size(cur) > limit:
            marks = [i + 1 for i, x in enumerate(cur[:-1]) if x[0] in PUNCT]
            if marks:
                flush(marks[-1])
            else:  # widest gap in the middle part
                lo, hi = len(cur) // 3, len(cur) - 2
                if lo < hi:
                    flush(max(range(lo, hi), key=lambda i: cur[i + 1][1] - cur[i][2]) + 1)
                else:  # one endless "word" from a recognition failure: there is nowhere to break
                    flush()
    flush()
    for i, c in enumerate(out):
        nxt = out[i + 1][0] if i + 1 < len(out) else c[1] + 5
        c[1] = max(c[1], min(max(c[1] + 0.25, c[0] + 1.0), nxt))
    return out


NUM = "零一二三四五六七八九十百两半0-9"
MATH = [
    (re.compile(r"西塔|(?<![A-Za-z])theta(?![A-Za-z])", re.I), "θ"),
    (re.compile(r"阿尔法|(?<![A-Za-z])alpha(?![A-Za-z])", re.I), "α"),
    (re.compile(r"贝塔|(?<![A-Za-z])beta(?![A-Za-z])", re.I), "β"),
    (re.compile(r"伽[马玛]|(?<![A-Za-z])gamma(?![A-Za-z])", re.I), "γ"),
    (re.compile(r"德尔塔|(?<![A-Za-z])delta(?![A-Za-z])", re.I), "Δ"),
    (re.compile(r"(?<![A-Za-z])lambda(?![A-Za-z])|兰[姆布]达", re.I), "λ"),
    (re.compile(r"(?<![A-Za-z])epsilon(?![A-Za-z])|[艾伊]普西[隆龙]", re.I), "ε"),
    (re.compile(r"(?<![A-Za-z])phi(?![A-Za-z])", re.I), "φ"),
    (re.compile(r"(?<![A-Za-z])rho(?![A-Za-z])", re.I), "ρ"),
    (re.compile(r"(?<![A-Za-z])psi(?![A-Za-z])", re.I), "ψ"),
    (re.compile(r"(?<![A-Za-z])dert(?![A-Za-z])", re.I), "Δ"),
    (re.compile(r"(?<=tan) ?[β的] ?(?=α)"), " "),  # "tangent α"
    (re.compile(r"(?<![A-Za-z])y ?a(?= ?等于 ?f)"), "y"),  # "y 啊等于 f(x)"
    (re.compile(r"(?<![A-Za-z])(?:cosine|cosin)(?![A-Za-z])", re.I), "cos"),
    (re.compile(r"(?<![A-Za-z])sine(?![A-Za-z])", re.I), "sin"),
    (re.compile(r"(?<![A-Za-z])pi(?![A-Za-z])", re.I), "π"),
    (re.compile(rf"(?<=分之)派|(?<=分之[{NUM}])派|(?<=[二三四五六七八九十百千两负0-9])派(?![人别系出生遣送])"
                r"|(?<=[到取于是以])派(?=[\s，。、；？！a-zA-Zθ的到闭啊了]|$)|派(?= ?[a-zA-Z](?![a-zA-Z]))"), "π"),
    # 闭区间 is heard as "b 区间"; "a b 区间" with a single letter before b stays as it is
    (re.compile(r"(?<![A-Za-z])([A-Za-z]) ?([A-Za-z]) ?[bB] ?区间"), r"\1\2 闭区间"),
    (re.compile(r"(?<=[零0]) ?([A-Za-z]) ?[bB] ?区间"), r" \1 闭区间"),
    (re.compile(r"(?<![A-Za-z])(?<![A-Za-z] )[bBvV] ?区间|(?<![A-Za-z])(?<![A-Za-z] )[bB] ?时间(?= ?[A-Za-z\[])"), "闭区间"),
    (re.compile(r"闭区间 ?([A-Za-z]) ?(?!\1)([A-Za-z])(?![A-Za-z])"), r"闭区间 [\1, \2]"),
    (re.compile(r"(?<![A-Za-z])([fgFG]) ?([xyt])(?! ?(?!d ?[xyt])[A-Za-z(])"), r"\1(\2)"),
]


def tidy(text, math=False):
    if math:
        for p, r in MATH:
            text = p.sub(r, text)
    cjk = r"\u4e00-\u9fff"
    sym = r"A-Za-z0-9θπαβγΔλεφρψ"
    text = re.sub(rf"(?<=[{cjk}])(?=[{sym}(\[])|(?<=[{sym})\]])(?=[{cjk}])", " ", text)
    text = re.sub(r"\s*([，。？！；：、])\s*", r"\1", text)
    text = re.sub(rf"(?<=[{cjk}])\s+(?=[{cjk}])", "", text)
    return re.sub(r"\s+", " ", text).strip()


def hms(t, sep=None):
    if sep is None:
        t = int(t)
        return f"{t//3600:02d}:{t//60%60:02d}:{t%60:02d}"
    ms = int(round(t * 1000))
    return f"{ms//3600000:02d}:{ms//60000%60:02d}:{ms//1000%60:02d}{sep}{ms%1000:03d}"


def suspicious(text, dur, context=""):
    """Return a reason when a segment looks like a recognition failure."""
    n = sum(kept(c) for c in text)
    if dur >= 5 and n / dur > 10:
        return "字数异常多"
    if dur >= 8 and n / dur < 0.8:
        return "可能漏字"
    if re.search(r"(.{2,20}?)(?:[，。、 ]?\1){4,}", text):
        return "内容重复"
    if context:
        if "常用词" in text or "课堂录音" in text:
            return "疑似照抄术语表"
        terms = [t for t in re.split(r"[、，。：\s]+", context) if len(t) >= 2]
        run = 0
        for t in re.split(r"[、，。：\s]+", text):
            run = run + 1 if t in terms else 0
            if run >= 5:
                return "疑似照抄术语表"
    return ""
