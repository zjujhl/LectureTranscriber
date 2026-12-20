"""Lecture video -> Word transcript + SRT subtitles, fully offline.

Run by gui.py as:  python engine.py job.json
job = {"files": [...], "course": "", "terms": "", "language": "Chinese", "srt": true, "math": true}
Progress is printed as lines starting with @@ followed by JSON.
"""
import ctypes
import datetime
import gc
import hashlib
import json
import os
import sys
import time
import traceback
import uuid
import warnings

os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"
os.environ["TRANSFORMERS_VERBOSITY"] = "error"
os.environ["HF_HUB_DISABLE_PROGRESS_BARS"] = "1"
warnings.filterwarnings("ignore")

import av
import numpy as np

import textproc as tp

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODELS = os.path.join(ROOT, "models")
WORK = os.path.join(ROOT, "work")
ASR = os.path.join(MODELS, "Qwen3-ASR-1.7B")
ALIGNER = os.path.join(MODELS, "Qwen3-ForcedAligner-0.6B")
SR = 16000
MIN_SEG, MAX_SEG = 15.0, 45.0
BATCH = 4


class UserError(Exception):
    """Message is shown to the user as it is."""


def emit(**kw):
    print("@@" + json.dumps(kw, ensure_ascii=False), flush=True)


# ---------- audio ----------

def level_spread(x):
    """Contrast between speech and background in dB; -inf for a silent channel."""
    h = SR // 10
    if len(x) < h * 20:
        return -np.inf
    db = 20 * np.log10(np.sqrt((x[:len(x) // h * h].reshape(-1, h).astype(np.float64) ** 2).mean(1)) + 1e-6)
    hi, lo = np.percentile(db, 95), np.percentile(db, 10)
    return -np.inf if hi < -55 else hi - max(lo, -75)


def sample_channels(path, index, n=6, secs=20):
    """Short excerpts of one audio stream, shape (channels, samples)."""
    parts = []
    with av.open(path) as c:
        st = c.streams[index]
        total = float(c.duration or 0) / av.time_base
        rs = av.AudioResampler(format="fltp", layout=st.layout.name, rate=SR)
        for k in range(n):
            if total:
                c.seek(int(total * (k + 0.5) / n * av.time_base))
            got = 0
            for f in c.decode(st):
                f.pts = None
                for r in rs.resample(f):
                    a = r.to_ndarray()
                    parts.append(a)
                    got += a.shape[1]
                if got >= secs * SR:
                    break
            if not total:
                break
    return np.concatenate(parts, axis=1) if parts else np.zeros((1, 0), np.float32)


def choose_source(path):
    """Pick the stream/channel with the clearest speech. Returns (stream index, channel or None for a mix, note)."""
    with av.open(path) as c:
        audio = [(s.index, s.channels) for s in c.streams.audio]
    if not audio:
        raise UserError("这个文件里没有声音，无法转写。")
    if len(audio) == 1 and audio[0][1] == 1:
        return audio[0][0], None, ""
    best = None
    for idx, _ in audio:
        x = sample_channels(path, idx)
        same = len(x) == 1 or (x.shape[1] and np.corrcoef(x[0], x[1])[0, 1] > 0.9)
        for ch, y in [(None, x.mean(0))] if same else list(enumerate(x)):
            sc = level_spread(y)
            if best is None or sc > best[0]:
                best = (sc, idx, ch)
    _, idx, ch = best
    note = f"选用第 {[a[0] for a in audio].index(idx)+1} 条音轨" + ("" if ch is None else f"的第 {ch+1} 声道")
    return idx, ch, note


def decode(path, index, channel, progress):
    """Return (int16 mono 16 kHz, knots) where knots map audio seconds to the video's own clock."""
    chunks, knots, n_in, bad = [], [], 0, 0
    with av.open(path) as c:
        st = c.streams[index]
        st.thread_type = "AUTO"
        origin = float(c.start_time or 0) / av.time_base
        total = float(c.duration or 0) / av.time_base
        rs = None
        key = None
        last = 0
        for pkt in c.demux(st):
            try:
                frames = pkt.decode()
            except av.error.FFmpegError:
                bad += 1
                continue
            for f in frames:
                if (f.sample_rate, f.layout.name, f.format.name) != key:
                    key = (f.sample_rate, f.layout.name, f.format.name)
                    rs = av.AudioResampler(format="fltp", layout=f.layout.name, rate=SR)
                t = float(f.pts * f.time_base) - origin if f.pts is not None else None
                if t is not None:
                    knots.append((n_in, t))
                n_in += f.samples / f.sample_rate
                f.pts = None
                for r in rs.resample(f):
                    a = r.to_ndarray()
                    a = a.mean(0) if channel is None else a[min(channel, len(a) - 1)]
                    chunks.append((np.clip(a, -1, 1) * 32767).astype(np.int16))
                if total and n_in - last > 60:
                    last = n_in
                    progress(min(n_in / total, 1))
    if not chunks:
        raise UserError("读不出这个文件里的声音，文件可能已损坏。")
    audio = np.concatenate(chunks)
    # average the clock offset over 10 s so packet jitter does not move single words
    if knots:
        k = np.array(knots)
        grp = (k[:, 0] // 10).astype(int)
        cnt = np.bincount(grp)
        ok = cnt > 0
        kx = np.bincount(grp, k[:, 0])[ok] / cnt[ok]
        ky = np.bincount(grp, k[:, 1])[ok] / cnt[ok]
        knots = np.stack([kx, ky - kx])
    else:
        knots = np.zeros((2, 1))
    return audio, knots, bad


def to_video_time(knots, t):
    return max(0.0, float(t + np.interp(t, knots[0], knots[1])))


# ---------- segmentation ----------

def loudness(audio):
    """dB per 50 ms."""
    h = SR // 20
    x = audio[:len(audio) // h * h].reshape(-1, h).astype(np.float32) / 32768
    return 20 * np.log10(np.sqrt((x ** 2).mean(1)) + 1e-6)


def speech_segments(audio, progress):
    import torch
    from silero_vad import get_speech_timestamps, load_silero_vad
    vad = load_silero_vad()
    x = torch.from_numpy(audio.astype(np.float32) / 32768)
    sp = get_speech_timestamps(x, vad, sampling_rate=SR, threshold=0.45, min_silence_duration_ms=300,
                               min_speech_duration_ms=200, speech_pad_ms=150, max_speech_duration_s=MAX_SEG - 5,
                               progress_tracking_callback=lambda p: progress(p / 100))
    sp = [(t["start"] / SR, t["end"] / SR) for t in sp]
    segs, i = [], 0
    while i < len(sp):
        j, best, best_score = i, i, -1.0
        while j < len(sp) and sp[j][1] - sp[i][0] <= MAX_SEG:
            gap = sp[j + 1][0] - sp[j][1] if j + 1 < len(sp) else 99
            length = sp[j][1] - sp[i][0]
            score = min(gap, 3) * (1 if length >= MIN_SEG else 0.3)
            if score >= best_score:
                best, best_score = j, score
            if gap >= 3:  # never bridge a long silence
                best = j
                break
            j += 1
        segs.append((sp[i][0], sp[best][1]))
        i = best + 1
    return segs


def level(x):
    """Bring a segment to a steady loudness (hand-held microphones drift)."""
    x = x.astype(np.float32) / 32768
    h = SR // 20
    if len(x) < h:
        return x
    e = np.sqrt((x[:len(x) // h * h].reshape(-1, h) ** 2).mean(1))
    loud = float(np.percentile(e, 80)) + 1e-6
    g = float(np.clip(0.1 / loud, 0.3, 18))
    return x * min(g, 0.95 / (float(np.abs(x).max()) + 1e-6))


# ---------- models ----------

def load_gpu():
    import torch
    if not torch.cuda.is_available():
        raise UserError("没有检测到可用的 NVIDIA 显卡，请检查显卡驱动后重试。")
    return torch


def free(torch):
    gc.collect()
    torch.cuda.empty_cache()


def recognise(audio, segs, context, language, cache, progress, on_text=lambda i, text: None):
    torch = load_gpu()
    done = {}
    if os.path.exists(cache):
        with open(cache, encoding="utf-8") as f:
            for line in f:
                try:
                    d = json.loads(line)
                    done[d["i"]] = d
                except ValueError:
                    pass
    todo = [i for i in range(len(segs)) if i not in done]
    if todo:
        from qwen_asr import Qwen3ASRModel
        model = Qwen3ASRModel.from_pretrained(ASR, dtype=torch.bfloat16, device_map="cuda:0",
                                              max_inference_batch_size=BATCH, max_new_tokens=1024)
        # side talk far below the lecturer's level makes the model recite the glossary: give it none
        loud = loudness(audio)
        lv = [float(np.percentile(loud[int(s * 20):max(int(e * 20), int(s * 20) + 1)], 80)) for s, e in segs]
        quiet = [x < np.median(lv) - tp.QUIET for x in lv]
        clip = lambda i: (level(audio[int(segs[i][0] * SR):int(segs[i][1] * SR)]), SR)

        def run(ids, ctx):
            try:
                r = model.transcribe(audio=[clip(i) for i in ids], language=language,
                                     context=["" if quiet[i] else ctx for i in ids])
            except torch.cuda.OutOfMemoryError:
                free(torch)
                if len(ids) == 1:
                    raise UserError("显存不够用。请关掉游戏、剪辑等占用显卡的软件后重试，已完成的部分会保留。")
                return [x for i in ids for x in run([i], ctx)]
            return [(x.text.strip(), x.language) for x in r]

        with open(cache, "a", encoding="utf-8") as f:
            for k in range(0, len(todo), BATCH):
                ids = todo[k:k + BATCH]
                for i, (text, lang) in zip(ids, run(ids, context)):
                    dur = segs[i][1] - segs[i][0]
                    flag = tp.suspicious(text, dur, context)
                    if flag:
                        t2, l2 = run([i], "")[0]
                        f2 = tp.suspicious(t2, dur)
                        if not f2:
                            text, lang, flag = t2, l2, ""
                    if quiet[i] and flag == "可能漏字":  # background noise, nothing to check
                        flag = ""
                    done[i] = dict(i=i, text=text, lang=lang, flag=flag)
                    if text and not quiet[i]:
                        on_text(i, text)
                    f.write(json.dumps(done[i], ensure_ascii=False) + "\n")
                f.flush()
                progress(len(done) / len(segs))
        del model
        free(torch)
    return [done[i] for i in range(len(segs))]


def align(audio, segs, res, progress):
    torch = load_gpu()
    from qwen_asr import Qwen3ForcedAligner
    model = Qwen3ForcedAligner.from_pretrained(ALIGNER, dtype=torch.bfloat16, device_map="cuda:0")
    ok = set(x.lower() for x in (model.get_supported_languages() or []))
    tokens = [[] for _ in segs]
    ids = [i for i, r in enumerate(res) if r["text"] and (not ok or (r["lang"] or "").lower() in ok)]
    size = BATCH
    k = 0
    while k < len(ids):
        b = ids[k:k + size]
        try:
            out = model.align(audio=[(level(audio[int(segs[i][0] * SR):int(segs[i][1] * SR)]), SR) for i in b],
                              text=[res[i]["text"] for i in b], language=[res[i]["lang"] for i in b])
            for i, r in zip(b, out):
                tokens[i] = [(x.text, x.start_time, x.end_time) for x in r]
        except torch.cuda.OutOfMemoryError:
            free(torch)
            if size > 1:
                size = 1
                continue
        except Exception:
            traceback.print_exc()
        k += len(b)
        progress(k / len(ids))
    del model
    free(torch)
    return tokens


# ---------- output ----------

def free_name(path):
    base, ext = os.path.splitext(path)
    k = 2
    while os.path.exists(path):
        path = f"{base} ({k}){ext}"
        k += 1
    return path


def write_docx(path, title, info, paras, flags, fmt):
    from docx import Document
    from docx.enum.text import WD_COLOR_INDEX
    from docx.oxml.ns import qn
    from docx.shared import Cm, Pt, RGBColor

    doc = Document()
    for s in doc.sections:
        s.left_margin = s.right_margin = Cm(2.5)
    for name, size in (("Normal", 11), ("Title", 20)):
        st = doc.styles[name]
        st.font.name = "Microsoft YaHei"
        st.element.get_or_add_rPr().get_or_add_rFonts().set(qn("w:eastAsia"), "微软雅黑")
        st.font.size = Pt(size)
    grey = RGBColor(0x80, 0x80, 0x80)
    doc.add_paragraph(title, style="Title")
    p = doc.add_paragraph()
    r = p.add_run(info)
    r.font.size, r.font.color.rgb = Pt(9), grey
    if flags:
        p = doc.add_paragraph()
        r = p.add_run("建议核对：" + "；".join(f"{tp.hms(t)}（{why}）" for t, why in flags) + "。正文里用黄色标出。")
        r.font.size = Pt(9)
    for para in paras:
        p = doc.add_paragraph()
        p.paragraph_format.space_after = Pt(8)
        p.paragraph_format.line_spacing = 1.4
        if isinstance(para, dict):
            m = max(1, round(para["pause"] / 60))
            r = p.add_run(f"（{tp.hms(para['start'])} 起约 {m} 分钟没有讲话）")
            r.font.size, r.font.color.rgb = Pt(9), grey
            continue
        r = p.add_run(f"[{tp.hms(para[0]['start'])}]  ")
        r.font.size, r.font.color.rgb = Pt(9), grey
        runs = []
        for s in para:
            if runs and bool(runs[-1][1]) == bool(s["flag"]):  # same look, same run
                runs[-1][0] += s["text"]
            else:
                runs.append([s["text"], s["flag"]])
        for text, flag in runs:
            r = p.add_run(fmt(text))
            if para[0]["quiet"]:
                r.font.color.rgb = grey
            if flag:
                r.font.highlight_color = WD_COLOR_INDEX.YELLOW
    doc.core_properties.title = title
    doc.core_properties.author = ""
    doc.save(path)


def write_srt(path, cues, fmt):
    with open(path, "w", encoding="utf-8-sig", newline="\r\n") as f:
        for i, (s, e, t) in enumerate(cues, 1):
            f.write(f"{i}\n{tp.hms(s, ',')} --> {tp.hms(e, ',')}\n{fmt(t)}\n\n")


# ---------- one file ----------

STAGES = [("读取声音", 0.03), ("查找讲话的部分", 0.09), ("识别文字", 0.75), ("对齐时间", 0.12), ("生成文件", 0.01)]


def build_context(job):
    course, terms = job.get("course", "").strip(), job.get("terms", "").strip()
    if not course and not terms:
        return ""
    s = f"{course}课堂录音。" if course else "课堂录音。"
    return s + (f"常用词：{terms}" if terms else "")


def fingerprint(path):
    """Knows a video again after it was moved or renamed, without reading all of it."""
    size = os.path.getsize(path)
    h = hashlib.sha1(str(size).encode())
    with open(path, "rb") as f:
        for k in range(5):
            f.seek(max(0, size - 2 ** 20) * k // 4)
            h.update(f.read(2 ** 20))
    return h.hexdigest()


def no_access(folder, job):
    hint = "请换一个输出文件夹再试。" if job.get("outdir") else "请把视频移到别的文件夹再试。"
    return UserError(f"没有权限把结果写到 {folder}，{hint}")


def check_folder(folder, job):
    """Find out before the long work, not after it, that the results cannot be saved."""
    probe = os.path.join(folder, f"~{uuid.uuid4().hex}.tmp")
    try:
        open(probe, "xb").close()
    except OSError:
        raise no_access(folder, job)
    try:
        os.remove(probe)
    except OSError:
        pass


def process(path, job, number, count):
    t0 = time.time()
    name = os.path.basename(path)
    state = dict(stage=0, sent=(-1, 0.0))

    def progress(frac):
        now = time.time()
        if state["sent"][0] == state["stage"] and now - state["sent"][1] < 0.3 and frac < 1:
            return
        state["sent"] = (state["stage"], now)
        base = sum(w for _, w in STAGES[:state["stage"]])
        emit(type="progress", file=number, files=count, name=name, stage=STAGES[state["stage"]][0],
             frac=round(base + STAGES[state["stage"]][1] * min(max(frac, 0), 1), 4), elapsed=round(time.time() - t0, 1))

    def stage(i):
        state["stage"] = i
        progress(0)

    if not os.path.isfile(path):
        raise UserError("找不到这个文件。")
    folder = job.get("outdir") or os.path.dirname(path)
    stem = os.path.splitext(name)[0]
    check_folder(folder, job)
    stage(0)
    try:
        index, channel, note = choose_source(path)
        audio, knots, bad = decode(path, index, channel, progress)
    except av.error.FFmpegError:
        traceback.print_exc()
        raise UserError("打不开这个文件，格式可能不支持，或文件已损坏。")
    dur = len(audio) / SR

    context = build_context(job)
    language = job.get("language") or None
    key = hashlib.sha1(json.dumps([fingerprint(path), context, language, index, channel,
                                   MIN_SEG, MAX_SEG]).encode()).hexdigest()[:16]
    work = os.path.join(WORK, key)
    os.makedirs(work, exist_ok=True)

    stage(1)
    sf_path = os.path.join(work, "segments.json")
    if os.path.exists(sf_path):
        segs = json.load(open(sf_path, encoding="utf-8"))
    else:
        segs = speech_segments(audio, progress)
        with open(sf_path + ".tmp", "w", encoding="utf-8") as f:
            json.dump(segs, f)
        os.replace(sf_path + ".tmp", sf_path)
    if not segs:
        raise UserError("没有找到讲话声。")

    stage(2)
    fmt = lambda t: tp.tidy(t, job.get("math", False))
    res = recognise(audio, segs, context, language, os.path.join(work, "asr.jsonl"), progress,
                    lambda i, t: emit(type="text", file=number, t=tp.hms(to_video_time(knots, segs[i][0])), text=fmt(t)))
    stage(3)
    tokens = align(audio, segs, res, progress)

    stage(4)
    items, loud = [], loudness(audio)
    for (s, e), r, tok in zip(segs, res, tokens):
        units = tp.timed_units(r["text"], tok, s, e)
        for u in units:
            a = min(int(u[1] * 20), len(loud) - 1)
            word = any(tp.kept(c) for c in u[0])
            u.append(float(loud[a:max(a + 1, int(u[2] * 20) + 1)].max()) if word else None)
            u[1], u[2] = to_video_time(knots, u[1]), to_video_time(knots, u[2])
        items.append(dict(start=s, end=e, units=units, flag=r["flag"]))
    with open(os.path.join(work, "raw.json"), "w", encoding="utf-8") as f:
        json.dump([dict(start=to_video_time(knots, s), end=to_video_time(knots, e), text=r["text"], flag=r["flag"])
                   for (s, e), r in zip(segs, res)], f, ensure_ascii=False, indent=1)
    units = tp.join_segments(items)
    if not units:
        raise UserError("没有识别出文字。")
    sents = tp.sentences(units)
    paras = tp.paragraphs(sents)
    flags = [(to_video_time(knots, s), r["flag"]) for (s, _), r in zip(segs, res) if r["flag"]]
    info = f"视频时长 {tp.hms(dur)}　转写日期 {datetime.date.today():%Y-%m-%d}"
    if job.get("course", "").strip():
        info = f"课程：{job['course'].strip()}　" + info
    info += "\n由本机语音识别自动生成，未经人工校对；方括号里是视频时间。"
    if any(s["quiet"] for s in sents):
        info += "灰色文字是声音很小的部分，多为课前课间的闲谈，不太准确。"
    outputs = []
    try:
        p = free_name(os.path.join(folder, stem + "_文字稿.docx"))
        write_docx(p, stem, info, paras, flags, fmt)
        outputs.append(p)
        if job.get("srt", True):
            p = free_name(os.path.join(folder, stem + ".srt"))
            write_srt(p, tp.cues(units), fmt)
            outputs.append(p)
    except PermissionError:
        raise no_access(folder, job)
    progress(1)
    chars = sum(sum(tp.kept(c) for c in s["text"]) for s in sents)
    emit(type="done", file=number, files=count, name=name, outputs=outputs, seconds=round(time.time() - t0),
         duration=round(dur), chars=chars, flags=[dict(t=tp.hms(t), why=w) for t, w in flags], note=note, video=path, bad_packets=bad, work=work)


def only_one():
    """The graphics card holds one model at a time, so the window and the command take turns."""
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateMutexW(None, False, "Local\\LectureTranscriberEngine")  # released when this process ends
    return ctypes.get_last_error() != 183


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    with open(sys.argv[1], encoding="utf-8") as f:
        job = json.load(f)
    if os.path.basename(sys.argv[1]).startswith("job-"):  # one-off file from the command line
        os.remove(sys.argv[1])
    try:  # keep the computer awake while working
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001)
    except Exception:
        pass
    failed = 0
    busy = not only_one()
    for i, path in enumerate(job["files"], 1):
        try:
            if busy:
                raise UserError("另一个转写正在进行，显存不够同时转两个，请等它完成后再试。")
            process(path, job, i, len(job["files"]))
        except UserError as e:
            failed += 1
            emit(type="error", file=i, files=len(job["files"]), name=os.path.basename(path), message=str(e))
        except Exception as e:
            failed += 1
            traceback.print_exc()
            emit(type="error", file=i, files=len(job["files"]), name=os.path.basename(path),
                 message=f"出现意外错误：{type(e).__name__}: {e}")
    emit(type="finished", failed=failed)


if __name__ == "__main__":
    main()
