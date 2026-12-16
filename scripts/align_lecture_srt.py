#!/usr/bin/env python3
"""
按顶部课程表将讲记 md（如 refs/xmfw/s3/s3-ydw3-smwc.md）与对应音频对齐，生成 SRT 字幕与审计报告。

特性：
  1. 课程表 + 正文解析：从 md 顶部 Markdown 表格读取课次与 .mp3 文件名映射；
     严格按 `^##\\s+第(\\d+)课(?!（续）)` 切分正文，保留内部子标题，合并 `第43课` 与 `第43课（续）` 并去重。
  2. 无稿开头/结尾开示裁剪：全局对齐后定位可靠密集锚点区间 [h_start, h_end]；
     若开头或结尾存在较长无锚点片段（>=40 字或 >=15s，仅零星 1-2 字巧合命中），
     则在边界留少量余量裁剪 `hyp` 后重新对齐，不为无稿开示生成字幕，并在报告中记录裁剪区间与摘要。
     同时自动检测文末未朗读的「思考题」块，避免伪造超时字幕。
  3. 藏汉/川音模糊拼音：`--accent sichuan`（默认开启）归并 z/zh, c/ch, s/sh, n/l, r/l, f/h, an/ang, en/eng, in/ing。
  4. 硬件与流水线控制：支持 `--device auto|xpu|cpu`（默认 auto -> Intel Arc XPU，限额 8GB）、
     `--cpu-limit 80`（Windows Job Object 硬限 + 线程数控制）、`--skip-missing`、`--align-only`、`--workers`（<=6）。

输出：
  subtitles/asr/<音频名>.json
  subtitles/asr/<音频名>.srt
  subtitles/srt/s3-ydw3-smwc/<音频名>.srt
  subtitles/srt/s3-ydw3-smwc/report/<音频名>.report.txt
"""

import argparse
import bisect
import concurrent.futures
import json
import os
import re
import subprocess
import time
from difflib import SequenceMatcher
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MD = ROOT / "refs" / "xmfw" / "s3" / "s3-ydw3-smwc.md"
ASR_DIR = ROOT / "subtitles" / "asr"
SRT_DIR = ROOT / "subtitles" / "srt"

SR = 16000
XPU_MEM_GB = 8
CLAUSE_PUNCT = "，。！？；：、…"
CLOSE_PUNCT = "”’」』）》"
STRIP_TAIL = "，。、；：…—"
MAX_LINE = 20
MIN_LINE = 6
MIN_DUR = 1200
READ_MS = 120
MIN_SHOW, MAX_SHOW = 1000, 2500
CHUNK_S = 1800
JOIN_GAP = 2000
UNREAD = 0.3
UNREAD_FIND = 6
MERGE_MAX = 16
LOW_MATCH = 0.5
CHAR_MS = 250
LONG_CUE = 8000
DIFF_REPORT = 8
DIFF_HEARD = 30
MOVE_MIN = 8
MOVE_SCORE = 80
MOVE_GAIN = 25

# 无稿开头/结尾裁剪阈值与余量
TRIM_MIN_UNITS = 40
TRIM_MIN_MS = 15000
TRIM_MARGIN_MIN_UNITS = 10
TRIM_MARGIN_MAX_UNITS = 30
TRIM_MARGIN_MIN_MS = 2000
TRIM_MARGIN_MAX_MS = 5000

LABEL = re.compile(r"^(?:问|答)[：:]")
ATTRIB = re.compile(r"（[^（）]{1,8}(?:法师|堪布|上师|仁波切|喇嘛)）")
SKIP_LINE = re.compile(
    r"^(?:本稿为内部学习所用|import\s|\[\^[^\]]*\]:|\[\d+\]|(?:[-*+]\s+)?\[[^\]]*\]\([^)]*\)\s*$|[-*_]{3,}\s*$)"
)
FOOTNOTE_RULE = re.compile(r"^-{10,}$")
FOOTNOTE_REF = re.compile(r"\[\\?\[[^\]]*\\?\]\](?:\([^)]*\))?")
FOOTNOTE_BODY = re.compile(r"^\[\\?\[[^\]]*\\?\]\](?:\([^)]*_ftnref[^)]*\)|(?:\([^)]*\))?\s*)")
ANSWER_HEAD = re.compile(r"^第.{1,3}品\s*思考题答案$")

LESSON_SPLIT = re.compile(r"^##\s+第(\d+)课(?!（续）).*$", re.M)
CONT_HEAD = re.compile(r"^##\s+第(\d+)课（续）.*$", re.M)
TABLE_ROW = re.compile(r"^\|\s*(\d+)\s*\|(.+)$")
MD_LINK = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")

TOKEN_RUN = re.compile(r"[0-9０-９A-Za-zＡ-Ｚａ-ｚ\u3400-\u9fff\uf900-\ufaff]+")
DIGITS = re.compile(r"[0-9０-９]+|.", re.S)
SENT_END = re.compile(rf"[。！？][{CLOSE_PUNCT}]*$")
CN_DIGIT = "零一二三四五六七八九"
WIDE = str.maketrans("０１２３４５６７８９", "0123456789")


# ---------- 文稿解析 ----------

def parse_lessons_arg(spec):
    """解析如 '1-53'、'1,3,5-10' 为有序去重课次集合。"""
    nums = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            lo, hi = int(a), int(b)
            if lo > hi:
                lo, hi = hi, lo
            nums.update(range(lo, hi + 1))
        else:
            nums.add(int(part))
    return nums


def parse_table(md_text):
    """从顶部 Markdown 表格解析 {课次: mp3文件名}。"""
    mapping = {}
    for line in md_text.splitlines():
        m = TABLE_ROW.match(line.strip())
        if not m:
            continue
        num = int(m.group(1))
        for link_txt, url in MD_LINK.findall(m.group(2)):
            if url.lower().endswith(".mp3") or link_txt.lower().endswith(".mp3"):
                fname = unquote(url.rsplit("/", 1)[-1]).strip() or link_txt.strip()
                mapping[num] = fname
                break
    return mapping


def clean(body):
    """去掉 md 标记、多行组件标签（如 <SectionAudio ... />）、脚注、问答标签、说话人署名，按段落换行。"""
    body = re.sub(r"<[A-Za-z][A-Za-z0-9]*\b[^>]*/>", "", body, flags=re.S)
    lines = []
    for raw in body.splitlines():
        line = raw.strip()
        if FOOTNOTE_RULE.match(line) or ANSWER_HEAD.match(line):
            break
        if not line or SKIP_LINE.match(line) or FOOTNOTE_BODY.match(line):
            continue
        line = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", line)
        line = FOOTNOTE_REF.sub("", line)
        line = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", line)
        line = re.sub(r"\[\d+\]|\[\^[^\]]*\]|<[^>]+>", "", line)
        line = re.sub(r"^(?:#{1,6}\s+|>\s*|[-*+]\s+)", "", line)
        line = line.replace("**", "").replace("__", "")
        line = FOOTNOTE_REF.sub("", line)
        line = LABEL.sub("", ATTRIB.sub("", line)).strip()
        if line:
            lines.append(line)
    return "\n".join(lines)


def parse_md_lessons(md_path):
    """解析 md 顶部表格和各课正文，返回 [(课次, 音频文件名, 标题, 清洗后正文, 备注)]。"""
    md_text = md_path.read_text("utf-8")
    table = parse_table(md_text)
    splits = list(LESSON_SPLIT.finditer(md_text))
    raw_bodies = {}
    for idx, m in enumerate(splits):
        num = int(m.group(1))
        start = m.end()
        end = splits[idx + 1].start() if idx + 1 < len(splits) else len(md_text)
        raw_bodies[num] = (m.group(0).lstrip("#").strip(), md_text[start:end])

    lessons = []
    for num in sorted(table):
        if num not in raw_bodies:
            continue
        title, raw = raw_bodies[num]
        notes = []
        cont = CONT_HEAD.search(raw)
        if cont:
            part1 = clean(raw[:cont.start()])
            part2 = clean(raw[cont.end():])
            if part2 and part2 in part1:
                text = part1
                notes.append(f"已合并 第{num:02d}课 与 第{num:02d}课（续）（检测到（续）与前文重复，已自动去重）")
            elif part2:
                text = f"{part1}\n{part2}".strip()
                notes.append(f"已合并 第{num:02d}课 与 第{num:02d}课（续）")
            else:
                text = part1
        else:
            text = clean(raw)
        if text.strip():
            lessons.append((num, table[num], title, text, notes))
    return lessons


# ---------- 读音 ----------

def read_number(s, next_ch):
    """阿拉伯数字串的中文读法：年份、长串逐位读，其余按数值读。"""
    if len(s) > 4 or (s.startswith("0") and len(s) > 1) or next_ch == "年":
        return "".join(CN_DIGIT[int(c)] for c in s)
    out, zero = "", False
    for i, c in enumerate(s):
        d = int(c)
        if d == 0:
            zero = True
            continue
        if zero and out:
            out += "零"
        zero = False
        out += CN_DIGIT[d] + ("", "十", "百", "千")[len(s) - 1 - i]
    return (out[1:] if out.startswith("一十") else out) or "零"


def fuzzy(py, accent="sichuan"):
    """归并口音中容易混的音：
    - base: z/zh, c/ch, s/sh, n/l, an/ang, en/eng, in/ing
    - sichuan: 在 base 基础上保守加入 r/l、f/h（藏汉/川音常见混淆）
    - none: 不做模糊归并
    """
    if accent == "none":
        return py
    py = re.sub(r"^([zcs])h", r"\1", py)
    if accent == "sichuan":
        py = re.sub(r"^[nr](?!g)", "l", py)
        py = re.sub(r"^f", "h", py)
    else:
        py = re.sub(r"^n(?!g)", "l", py)
    return re.sub(r"([aei])ng$", r"\1n", py)


def pinyin(chars, accent="sichuan"):
    from pypinyin import lazy_pinyin

    py = lazy_pinyin("".join(chars), errors=lambda s: list(s.lower()))
    if len(py) != len(chars):
        raise ValueError(f"拼音转换后字数不一致：{''.join(chars)}")
    return [fuzzy(p, accent) for p in py]


def ref_units(text, accent="sichuan"):
    """文稿展开成读音单位 [(字位置, 拼音)]。"""
    units = []
    for run in TOKEN_RUN.finditer(text):
        pos, chars = [], []
        for m in DIGITS.finditer(run.group()):
            s, p0 = m.group().translate(WIDE), run.start() + m.start()
            if s.isdigit():
                r = read_number(s, text[run.start() + m.end():][:1])
                pos += [p0 + min(len(s) - 1, q * len(s) // len(r)) for q in range(len(r))]
                chars += list(r)
            else:
                pos.append(p0)
                chars.append(s)
        units += zip(pos, pinyin(chars, accent))
    return units


def hyp_units(hyp, accent="sichuan"):
    """识别结果展开成 [(拼音, 起, 止, 识别字)]。"""
    units, run = [], []

    def flush():
        if run:
            units.extend((p, s, e, t) for p, (t, s, e) in zip(pinyin([t for t, _, _ in run], accent), run))
            run.clear()

    for t, s, e in hyp:
        if len(t) == 1:
            run.append((t, s, e))
            continue
        flush()
        syl = pinyin(list(read_number(t, "")), accent) if t.isdigit() else [t.lower()]
        step = (e - s) / len(syl)
        units += [(p, round(s + step * k), round(s + step * (k + 1)), t) for k, p in enumerate(syl)]
    flush()
    return units


# ---------- 识别与资源限制 ----------

def audio_chunks(path):
    """流式解码，每次给 CHUNK_S 秒。"""
    import numpy as np

    p = subprocess.Popen(
        ["ffmpeg", "-v", "error", "-i", str(path), "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"],
        stdout=subprocess.PIPE,
    )
    while pcm := p.stdout.read(CHUNK_S * SR * 2):
        yield np.frombuffer(pcm, np.int16).astype(np.float32) / 32768
    if p.wait():
        raise RuntimeError(f"ffmpeg 解码失败：{path}")


def limit_cpu(percent):
    """Windows 上用 Job Object 硬性限制本进程及子进程总 CPU 占用，并调低优先级。"""
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    job = k32.CreateJobObjectW(None, None)
    info = (wintypes.DWORD * 2)(0x1 | 0x4, int(percent * 100))
    me = k32.GetCurrentProcess()
    if not (job and k32.SetInformationJobObject(job, 15, info, ctypes.sizeof(info))
            and k32.AssignProcessToJobObject(job, me)):
        raise ctypes.WinError(ctypes.get_last_error())
    k32.SetPriorityClass(me, 0x4000)
    return job


_model = None
_threads = None
_job = None


def asr(audio_path, cache, device):
    if cache.exists():
        return json.loads(cache.read_text("utf-8"))
    global _model
    if _model is None:
        import torch
        from funasr import AutoModel

        if device == "auto":
            device = "xpu" if hasattr(torch, "xpu") and torch.xpu.is_available() else "cpu"
        name = torch.xpu.get_device_name(0) if device.startswith("xpu") else "CPU"
        if device.startswith("xpu"):
            torch.xpu.set_per_process_memory_fraction(
                min(XPU_MEM_GB * 2**30 / torch.xpu.get_device_properties(0).total_memory, 1)
            )
        print(f"识别设备：{device}（{name}）", flush=True)
        extra = {"ncpu": _threads} if _threads else {}
        _model = AutoModel(
            model="paraformer-zh",
            vad_model="fsmn-vad",
            device=device,
            disable_update=True,
            disable_pbar=True,
            **extra,
        )
        if _threads:
            torch.set_num_threads(_threads)
    t0, base, data = time.time(), 0, []
    for audio in audio_chunks(audio_path):
        out = _model.generate(input=audio, batch_size_s=300)
        if out and out[0].get("text"):
            res = out[0]
            tokens = res["text"].split() if " " in res["text"] else list(res["text"])
            stamps = res.get("timestamp", [])
            if len(tokens) != len(stamps):
                raise ValueError(f"识别字数 {len(tokens)} 与时间戳数 {len(stamps)} 不一致")
            data += [[t, s + base, e + base] for t, (s, e) in zip(tokens, stamps)]
        base += len(audio) * 1000 // SR
    cost = max(time.time() - t0, 1e-3)
    print(f"识别 {audio_path.name} ({base / 60000:.1f} 分钟) 用时 {cost:.1f}s（{base / 1000 / cost:.0f} 倍速）", flush=True)
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
    return data


# ---------- 对齐与无稿开示裁剪 ----------

def codes(syllables, table):
    return "".join(chr(0xE000 + table.setdefault(s, len(table))) for s in syllables)


def anchors(ops):
    eq = [(i1, i2, j1, j2) for tag, i1, i2, j1, j2 in ops if tag == "equal"]
    keep = []
    for n, (i1, i2, j1, j2) in enumerate(eq):
        prev = eq[n - 1] if n else (0, 0, 0, 0)
        nxt = eq[n + 1] if n + 1 < len(eq) else None
        gap_prev = max(i1 - prev[1], j1 - prev[3])
        gap_next = max(nxt[0] - i2, nxt[2] - j2) if nxt else 0
        if i2 - i1 >= 3 or i2 - i1 >= (max(gap_prev, gap_next) + 1) / 2:
            keep.append((i1, i2, j1, j2))
    return keep


def spread(n, segs):
    durs = [max(e - s, 1) for s, e in segs]
    total = sum(durs)

    def at(x, start):
        for (s, _), d in zip(segs, durs):
            if x < d or (not start and x <= d):
                return s + x
            x -= d
        return segs[-1][1]

    return [(round(at(total * m / n, True)), round(at(total * (m + 1) / n, False))) for m in range(n)]


def squeeze(text, ref, k, j, t0, t1):
    n = j - k
    if t0 is None:
        t0 = t1 - CHAR_MS * n
    if t1 is None:
        t1 = t0 + CHAR_MS * n
    step = (t1 - t0) / n
    if step <= CHAR_MS * 1.5:
        return [(round(t0 + step * m), round(t0 + step * (m + 1))) for m in range(n)]
    left = k
    while left < j and not any(c in CLAUSE_PUNCT + "\n" for c in text[ref[left - 1][0] if left else 0:ref[left][0]]):
        left += 1
    return (
        [(round(t0 + CHAR_MS * m), round(t0 + CHAR_MS * (m + 1))) for m in range(left - k)]
        + [(round(t1 - CHAR_MS * (j - m)), round(t1 - CHAR_MS * (j - m - 1))) for m in range(left, j)]
    )


def heard_text(units):
    out = []
    for n, u in enumerate(units):
        if n == 0 or len(u[3]) == 1 or u[3:] != units[n - 1][3:] or u[1] != units[n - 1][2]:
            out.append(u[3])
    return "".join(out)


def align(text, ref, hyp):
    """单调对齐，返回 (times, link, diffs, blocks)。"""
    from rapidfuzz.distance import Levenshtein

    table = {}
    a, b = codes([p for _, p in ref], table), codes([u[0] for u in hyp], table)
    blocks = anchors(Levenshtein.opcodes(a, b))
    times, link = [None] * len(ref), [None] * len(ref)

    def pin(i, h, size):
        for d in range(size):
            times[i + d] = hyp[h + d][1:3]
            link[i + d] = h + d

    def boundary(m):
        return m <= 0 or m >= len(ref) or any(c in CLAUSE_PUNCT + "\n" for c in text[ref[m - 1][0]:ref[m][0]])

    def fill(k, j, h0, h1):
        if k == j:
            return
        if h0 == h1:
            times[k:j] = squeeze(
                text, ref, k, j,
                times[k - 1][1] if k else None,
                times[j][0] if j < len(ref) else None,
            )
            return
        m = SequenceMatcher(None, a[k:j], b[h0:h1], autojunk=False).find_longest_match()
        if m.size >= 3 or (m.size == 2 and min(j - k, h1 - h0) <= 10):
            pin(k + m.a, h0 + m.b, m.size)
            fill(k, k + m.a, h0, h0 + m.b)
            fill(k + m.a + m.size, j, h0 + m.b + m.size, h1)
            return
        n, H = j - k, h1 - h0
        cuts = [m for m in range(k, j + 1) if boundary(m)]
        lead, tail = (cuts[0] - k, j - cuts[-1]) if cuts else (n, 0)
        wl = min(H, -(-lead * 3 // 2) + 2) if lead else 0
        wr = min(H, -(-tail * 3 // 2) + 2) if tail else 0
        if not cuts or H <= 2 * n + 4 or wl + wr >= H:
            times[k:j] = spread(n, [u[1:3] for u in hyp[h0:h1]])
            return
        if lead:
            times[k:k + lead] = spread(lead, [u[1:3] for u in hyp[h0:h0 + wl]])
        if tail:
            times[j - tail:j] = spread(tail, [u[1:3] for u in hyp[h1 - wr:h1]])
        if n - lead - tail:
            times[k + lead:j - tail] = spread(n - lead - tail, [u[1:3] for u in hyp[h0 + wl:h1 - wr]])

    i0 = j0 = 0
    for i1, i2, j1, j2 in blocks:
        pin(i1, j1, i2 - i1)
    for i1, i2, j1, j2 in blocks + [(len(ref), None, len(hyp), None)]:
        fill(i0, i1, j0, j1)
        i0, j0 = i2, j2

    diffs, last = [], -1
    for k in range(len(ref) + 1):
        if k < len(ref) and link[k] is None:
            continue
        h0 = link[last] + 1 if last >= 0 else 0
        h1 = link[k] if k < len(ref) else len(hyp)
        if k - last - 1 >= DIFF_REPORT or h1 - h0 >= DIFF_HEARD:
            t = hyp[h0][1] if h0 < len(hyp) else (hyp[-1][2] if hyp else 0)
            doc = text[ref[last + 1][0]:ref[k - 1][0] + 1] if k > last + 1 else ""
            diffs.append((t, doc, heard_text(hyp[h0:h1])))
        last = k
    return times, link, diffs, blocks


def sentences(text):
    out, start = [], 0
    for m in re.finditer(rf"[。！？][{CLOSE_PUNCT}]*|\n", text):
        if text[start:m.end()].strip():
            out.append((start, m.end()))
        start = m.end()
    if text[start:].strip():
        out.append((start, len(text)))
    return out


def find_moves(text, ref, hyp, times, link):
    from rapidfuzz import fuzz

    table = {}
    hyp_codes = codes([u[0] for u in hyp], table)
    pos = [p for p, _ in ref]
    taken = {j for j in link if j is not None}
    moves = []
    for s, e in sentences(text):
        ks = list(range(bisect.bisect_left(pos, s), bisect.bisect_left(pos, e)))
        if len(ks) < MOVE_MIN:
            continue
        cur = sum(link[k] is not None for k in ks) / len(ks)
        if cur >= 0.8:
            continue
        r = fuzz.partial_ratio_alignment(codes([ref[k][1] for k in ks], table), hyp_codes)
        if r is None or r.score < max(MOVE_SCORE, cur * 100 + MOVE_GAIN):
            continue
        h0, h1 = r.dest_start, r.dest_end
        if sum(j in taken for j in range(h0, h1)) > 0.3 * (h1 - h0):
            continue
        if hyp[h0][1] < times[ks[-1]][1] + 3000 and hyp[h1 - 1][2] > times[ks[0]][0] - 3000:
            continue
        for _ in range(3):
            if h0 and h0 - 1 not in taken and hyp[h0][1] - hyp[h0 - 1][2] < 300:
                h0 -= 1
            if h1 < len(hyp) and h1 not in taken and hyp[h1][1] - hyp[h1 - 1][2] < 300:
                h1 += 1
        moves.append((ks, h0, h1))
        taken.update(range(h0, h1))
    return moves


def split_unread(text, ref, link, hyp):
    from rapidfuzz import fuzz

    table = {}
    hyp_codes = codes([u[0] for u in hyp], table)
    pos = [p for p, _ in ref]
    keep, drop, start = [], [], 0
    for line in text.split("\n"):
        i, j = bisect.bisect_left(pos, start), bisect.bisect_left(pos, start + len(line))
        start += len(line) + 1
        if line.startswith("藏音") or (
            j > i
            and sum(link[k] is not None for k in range(i, j)) / (j - i) < UNREAD
            and not (j - i >= UNREAD_FIND and fuzz.partial_ratio(codes([p for _, p in ref[i:j]], table), hyp_codes) >= MOVE_SCORE)
        ):
            drop.append(line)
        else:
            keep.append(line)
    return "\n".join(keep), drop


def align_all(text, ref, hyp):
    times, link, diffs, _ = align(text, ref, hyp)
    moves = find_moves(text, ref, hyp, times, link)
    if not moves:
        return times, link, diffs, []
    moved_k = {k for ks, _, _ in moves for k in ks}
    moved_h = {j for _, h0, h1 in moves for j in range(h0, h1)}
    rest_k = [k for k in range(len(ref)) if k not in moved_k]
    rest_h = [j for j in range(len(hyp)) if j not in moved_h]
    t, l, diffs, _ = align(text, [ref[k] for k in rest_k], [hyp[j] for j in rest_h])
    for n, k in enumerate(rest_k):
        times[k], link[k] = t[n], rest_h[l[n]] if l[n] is not None else None
    notes = []
    for ks, h0, h1 in moves:
        a0, a1 = max(0, h0 - 3), min(len(hyp), h1 + 3)
        t, l, _, _ = align(text, [ref[k] for k in ks], hyp[a0:a1])
        for n, k in enumerate(ks):
            times[k], link[k] = t[n], a0 + l[n] if l[n] is not None else None
        notes.append((times[ks[0]][0], text[ref[ks[0]][0]:ref[ks[-1]][0] + 1]))
    return times, link, diffs, sorted(notes)


def detect_unread_questions(text, ref, link):
    """检测文末的「思考题」块是否在音频中朗读；未朗读则返回截断后的文稿及过滤说明。"""
    m = re.search(r"\n思考题(?:\n|$)", text)
    if not m or m.start() < len(text) * 0.55:
        return text, None
    q_pos = m.start()
    q_ks = [k for k, (p, _) in enumerate(ref) if p >= q_pos]
    if len(q_ks) < 6:
        return text, None
    hits = [link[k] is not None for k in q_ks]
    rate = sum(hits) / len(q_ks)
    max_run = cur = 0
    for h in hits:
        cur = cur + 1 if h else 0
        if cur > max_run:
            max_run = cur
    if rate < 0.25 or (rate < 0.40 and max_run < 12):
        dropped_text = text[q_pos + 1:].strip()
        n_lines = len([x for x in dropped_text.splitlines() if x.strip()])
        return text[:q_pos].rstrip(), f"未朗读思考题（文末 {n_lines} 行 / {len(q_ks)} 读音字，命中 {sum(hits)} 字/{rate:.1%}，最长连续 {max_run} 字，已过滤不出字幕）"
    return text, None


def find_reliable_bounds(blocks, units):
    """将全局对齐锚点聚集成密集区域，过滤掉开头/结尾无稿区域里的零星巧合命中，
    返回可靠区间 (k_start, k_end, h_start, h_end)（均为闭区间下标），找不到则返回 None。"""
    if not blocks or not units:
        return None
    clusters = []
    cur = [blocks[0]]
    for blk in blocks[1:]:
        prev = cur[-1]
        gap_h = blk[2] - prev[3]
        gap_i = blk[0] - prev[1]
        gap_ms = units[blk[2]][1] - units[prev[3] - 1][2]
        prev_sz = prev[1] - prev[0]
        cur_sz = blk[1] - blk[0]
        if (gap_h <= 40 or gap_ms <= 15000) and gap_i <= 40:
            cur.append(blk)
        elif gap_h <= 80 and gap_i <= 60 and (prev_sz >= 3 and cur_sz >= 3):
            cur.append(blk)
        else:
            clusters.append(cur)
            cur = [blk]
    clusters.append(cur)

    total_anchors = sum(b[1] - b[0] for b in blocks)
    sustained = []
    for cl in clusters:
        cl_anchors = sum(b[1] - b[0] for b in cl)
        max_blk = max(b[1] - b[0] for b in cl)
        if cl_anchors >= 12 or (max_blk >= 6 and cl_anchors >= 8) or cl_anchors >= total_anchors * 0.2:
            sustained.append(cl)
    if not sustained:
        return None
    first_cl, last_cl = sustained[0], sustained[-1]
    return (
        first_cl[0][0],
        last_cl[-1][1] - 1,
        first_cl[0][2],
        last_cl[-1][3] - 1,
    )


def trim_unscripted_units(text, ref, units):
    """初步全局对齐后，裁剪开头和结尾的长段无稿录音（如课前念诵、课后开示），返回 (trimmed_units, trim_info)。"""
    times, link, diffs, blocks = align(text, ref, units)
    bounds = find_reliable_bounds(blocks, units)
    info = {"head": None, "tail": None}
    if not bounds:
        return units, info

    k_start, k_end, h_start, h_end = bounds
    cut_start, cut_end = 0, len(units)

    # 开头裁剪：h_start 之前体量大（>=40字或>=15s）且无密集可靠锚点
    if h_start > 0:
        head_ms = units[h_start][1] - units[0][1]
        if h_start >= TRIM_MIN_UNITS or head_ms >= TRIM_MIN_MS:
            m_units = min(TRIM_MARGIN_MAX_UNITS, max(TRIM_MARGIN_MIN_UNITS, k_start * 2))
            m_ms = min(TRIM_MARGIN_MAX_MS, max(TRIM_MARGIN_MIN_MS, k_start * 300))
            cs = h_start
            while cs > 0 and (h_start - cs) < m_units and (units[h_start][1] - units[cs - 1][1]) <= m_ms:
                cs -= 1
            if cs > 0:
                cut_start = cs
                head_slice = units[:cut_start]
                h_txt = heard_text(head_slice)
                info["head"] = {
                    "start_ms": head_slice[0][1],
                    "end_ms": head_slice[-1][2],
                    "dur_s": (head_slice[-1][2] - head_slice[0][1]) / 1000.0,
                    "units": len(head_slice),
                    "first60": h_txt[:60],
                    "last60": h_txt[-60:] if len(h_txt) > 60 else h_txt,
                }

    # 结尾裁剪：h_end 之后体量大（>=40字或>=15s）且无密集可靠锚点
    tail_count = len(units) - 1 - h_end
    if tail_count > 0:
        tail_ms = units[-1][2] - units[h_end][2]
        if tail_count >= TRIM_MIN_UNITS or tail_ms >= TRIM_MIN_MS:
            rem_ref = max(0, len(ref) - 1 - k_end)
            m_units = min(TRIM_MARGIN_MAX_UNITS, max(TRIM_MARGIN_MIN_UNITS, rem_ref * 2))
            m_ms = min(TRIM_MARGIN_MAX_MS, max(TRIM_MARGIN_MIN_MS, rem_ref * 300))
            ce = h_end + 1
            while ce < len(units) and (ce - (h_end + 1)) < m_units and (units[ce][2] - units[h_end][2]) <= m_ms:
                ce += 1
            if ce < len(units):
                cut_end = ce
                tail_slice = units[cut_end:]
                t_txt = heard_text(tail_slice)
                info["tail"] = {
                    "start_ms": tail_slice[0][1],
                    "end_ms": tail_slice[-1][2],
                    "dur_s": (tail_slice[-1][2] - tail_slice[0][1]) / 1000.0,
                    "units": len(tail_slice),
                    "first60": t_txt[:60],
                    "last60": t_txt[-60:] if len(t_txt) > 60 else t_txt,
                }

    return units[cut_start:cut_end], info


# ---------- 切分 ----------

def clauses(text):
    out, start, para = [], 0, 0
    for i, ch in enumerate(text):
        if ch == "\n":
            if i > start:
                out.append((start, i, para))
            start, para = i + 1, para + 1
        elif ch in CLAUSE_PUNCT:
            j = i + 1
            while j < len(text) and text[j] in CLAUSE_PUNCT + CLOSE_PUNCT:
                j += 1
            if j > start:
                out.append((start, j, para))
            start = j
    if start < len(text):
        out.append((start, len(text), para))
    return [(s, e, p) for s, e, p in out if text[s:e].strip()]


def word_starts(text):
    import jieba

    jieba.setLogLevel(60)
    starts, p = set(), 0
    for w in jieba.cut(text, HMM=False):
        starts.add(p)
        p += len(w)
    return starts


def build_cues(text, ref, times, hit):
    by_pos = {}
    for k, (p, _) in enumerate(ref):
        by_pos.setdefault(p, []).append(k)
    starts = word_starts(text)
    cues = []

    def emit(ks, s, e, para):
        if ks:
            cues.append({"text": text[s:e].strip(), "ks": ks, "para": para})

    for s, e, para in clauses(text):
        ks = [k for p in range(s, e) for k in by_pos.get(p, [])]
        stack = [(s, e, ks)]
        while stack:
            s0, e0, ks0 = stack.pop(0)
            if len(ks0) <= MAX_LINE:
                emit(ks0, s0, e0, para)
                continue
            lo, hi = len(ks0) // 4, len(ks0) - len(ks0) // 4
            cands = [m for m in range(lo, hi) if ref[ks0[m]][0] != ref[ks0[m - 1]][0]]
            cands = [m for m in cands if ref[ks0[m]][0] in starts] or cands or [len(ks0) // 2]
            cut = max(
                cands,
                key=lambda m: (
                    min(times[ks0[m]][0] - times[ks0[m - 1]][1], 1000) // 100,
                    -abs(m - len(ks0) / 2),
                ),
            )
            mid = ref[ks0[cut]][0]
            stack[:0] = [(s0, mid, ks0[:cut]), (mid, e0, ks0[cut:])]

    def dur(c):
        return times[c["ks"][-1]][1] - times[c["ks"][0]][0]

    def short(c):
        return len(c["ks"]) < MIN_LINE or dur(c) < MIN_DUR

    kept = []
    for n, c in enumerate(cues):
        if not any(hit[k] for k in c["ks"]) and dur(c) < MIN_DUR:
            nxt = cues[n + 1] if n + 1 < len(cues) else None
            prv = kept[-1] if kept else None
            if (
                nxt and nxt["para"] == c["para"] and not SENT_END.search(c["text"])
                and len(c["ks"]) + len(nxt["ks"]) <= MAX_LINE
            ):
                t = times[nxt["ks"][0]][0]
                for k in c["ks"]:
                    times[k] = (t, t)
                nxt["text"], nxt["ks"] = c["text"] + nxt["text"], c["ks"] + nxt["ks"]
                continue
            if prv and prv["para"] == c["para"] and len(prv["ks"]) + len(c["ks"]) <= MAX_LINE:
                t = times[prv["ks"][-1]][1]
                for k in c["ks"]:
                    times[k] = (t, t)
                prv["text"], prv["ks"] = prv["text"] + c["text"], prv["ks"] + c["ks"]
                continue
        kept.append(c)
    cues = kept

    merged = []
    for c in cues:
        if merged:
            p = merged[-1]
            gap = times[c["ks"][0]][0] - times[p["ks"][-1]][1]
            if (
                p["para"] == c["para"] and not SENT_END.search(p["text"]) and (short(p) or short(c))
                and len(p["ks"]) + len(c["ks"]) <= MERGE_MAX and -50 < gap < 300
            ):
                p["text"] += c["text"]
                p["ks"] += c["ks"]
                continue
        merged.append(c)

    for c in merged:
        c["start"] = times[c["ks"][0]][0]
        c["end"] = max(times[c["ks"][-1]][1], c["start"] + 200)
        c["match"] = sum(hit[k] for k in c["ks"]) / len(c["ks"])
        c["text"] = c["text"].rstrip(STRIP_TAIL) or c["text"]
        need = max(MIN_DUR, len(c["ks"]) * CHAR_MS * 2)
        if c["end"] - c["start"] > max(LONG_CUE, need * 2):
            got = [times[k] for k in c["ks"] if hit[k]]
            if got:
                mid = (got[0][0] + got[-1][1]) // 2
                lo = max(c["start"], min(mid - need // 2, c["end"] - need))
                c["start"], c["end"] = lo, lo + need
            else:
                c["start"] = c["end"] - need
    merged.sort(key=lambda c: c["start"])

    def need_fn(c):
        return min(max(len(c["text"]) * READ_MS, MIN_SHOW), MAX_SHOW)

    def flash(c):
        return c["end"] - c["start"] < need_fn(c) * 0.6

    def spare(c):
        d = c["end"] - c["start"]
        return max(d - max(MIN_SHOW, d * 0.6), 0)

    n = 0
    while n < len(merged):
        if not flash(merged[n]):
            n += 1
            continue
        m = n
        while m + 1 < len(merged) and flash(merged[m + 1]):
            m += 1
        run = merged[n:m + 1]
        prv = merged[n - 1] if n else None
        nxt = merged[m + 1] if m + 1 < len(merged) else None
        lo, hi = run[0]["start"], max(c["end"] for c in run)
        if nxt:
            hi = max(hi, nxt["start"])
        if prv:
            lo = min(lo, prv["end"])
        want = sum(need_fn(c) for c in run) - (hi - lo)
        if want > 0:
            after = spare(nxt) if nxt else 0
            before = spare(prv) if prv else 0
            x = min(after, max(want / 2, want - before))
            y = min(before, want - x)
            hi, lo = hi + x, lo - y
            if nxt:
                nxt["start"] = int(hi)
            if prv:
                prv["end"] = int(lo)
        scale = min((hi - lo) / sum(need_fn(c) for c in run), 1)
        t = lo
        for c in run:
            c["start"], t = int(t), t + need_fn(c) * scale
            c["end"] = int(t)
        n = m + 1

    for a, b in zip(merged, merged[1:]):
        a["end"] = max(min(a["end"] + 300, b["start"]), a["start"] + 200)
    if merged:
        merged[-1]["end"] += 300
    return merged


# ---------- 输出 ----------

def ts(ms):
    ms = max(0, int(ms))
    return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"


def write_srt(path, cues):
    lines = []
    for n, c in enumerate(cues, 1):
        lines += [str(n), f"{ts(c['start'])} --> {ts(c['end'])}", c["text"], ""]
    path.write_text("\n".join(lines), "utf-8")


def asr_cues(hyp):
    cues, cur = [], []
    for tok in hyp:
        if cur and (tok[1] - cur[-1][2] > 400 or len(cur) >= MAX_LINE):
            cues.append(cur)
            cur = []
        cur.append(tok)
    if cur:
        cues.append(cur)
    return [{"text": "".join(t for t, _, _ in c), "start": c[0][1], "end": c[-1][2]} for c in cues]


def enforce_monotonic_cues(cues, min_start_ms, max_end_ms):
    """将字幕时间限制在 [min_start_ms, max_end_ms] 内，并严格保证不倒挂、不重叠。"""
    if not cues:
        return cues
    min_dur = 50
    max_end_ms = max(max_end_ms, min_start_ms + min_dur * len(cues))

    for c in cues:
        s = max(min_start_ms, min(int(c["start"]), max_end_ms - min_dur))
        e = max(s + min_dur, min(int(c["end"]), max_end_ms))
        c["start"], c["end"] = s, e

    # 从左到右解决起始时间碰撞（例如开头标题被夹到 min_start_ms）
    for i in range(len(cues) - 1):
        a, b = cues[i], cues[i + 1]
        if a["end"] <= b["start"]:
            continue
        if b["start"] - a["start"] >= min_dur:
            a["end"] = b["start"]
            continue
        # 紧邻两条起点几乎重合：若下一条还有裕量，切一小段给上一条
        avail = b["end"] - a["start"]
        if avail >= min_dur * 2:
            take = min(max(min_dur, (a["end"] - a["start"])), max(min_dur, avail // 3), avail - min_dur)
            a["end"] = a["start"] + take
            b["start"] = a["end"]

    # 从右到左解决尾部挤压（保证严格的 a["end"] <= b["start"] 且每条 start < end）
    for i in range(len(cues) - 2, -1, -1):
        a, b = cues[i], cues[i + 1]
        if a["end"] > b["start"]:
            a["end"] = b["start"]
        if a["end"] - a["start"] < min_dur:
            a["start"] = max(min_start_ms, a["end"] - min_dur)
            if a["end"] <= a["start"]:
                # 极端情形：向后顺延 1ms 避免零时长
                a["end"] = a["start"] + 1
    return cues


def align_and_write(item):
    """纯对齐与输出（可安全在多进程 worker 中运行，要求 ASR JSON 已就绪）。"""
    (
        num,
        audio_name,
        title,
        text,
        notes,
        audio_path,
        out_dir,
        asr_dir,
        accent,
        homophones,
        drop_unread,
    ) = item
    stem = Path(audio_name).stem
    cache = asr_dir / f"{stem}.json"
    part = json.loads(cache.read_text("utf-8"))
    asr_dir.mkdir(parents=True, exist_ok=True)
    write_srt(asr_dir / f"{stem}.srt", asr_cues(part))

    full_units = hyp_units(part, accent)
    ref = ref_units(text, accent)

    # 1. 初次全局单调对齐，用于识别文末未朗读思考题及头尾无稿开示边界
    _, link0, _, _ = align(text, ref, full_units)
    text, q_note = detect_unread_questions(text, ref, link0)
    if q_note:
        notes = [*notes, q_note]
        ref = ref_units(text, accent)

    # 2. 裁剪无稿开头与结尾开示
    trimmed_units, trim_info = trim_unscripted_units(text, ref, full_units)

    # 3. 在裁剪后的区间上做完整对齐（含乱序句重排与可选逐行去未读）
    times, link, diffs, moves = align_all(text, ref, trimmed_units)
    dropped = []
    if drop_unread:
        text, dropped = split_unread(text, ref, link, trimmed_units)
        if dropped:
            ref = ref_units(text, accent)
            times, link, diffs, moves = align_all(text, ref, trimmed_units)

    hit = [j is not None for j in link]
    cues = build_cues(text, ref, times, hit)

    last_ms = part[-1][2] if part else 0
    if trim_info["tail"] is not None:
        max_end_ms = trimmed_units[-1][2] + 500
    else:
        max_end_ms = last_ms + 1000
    min_start_ms = trimmed_units[0][1] if trim_info["head"] is not None and trimmed_units else 0
    enforce_monotonic_cues(cues, min_start_ms, max_end_ms)

    out_dir.mkdir(parents=True, exist_ok=True)
    write_srt(out_dir / f"{stem}.srt", cues)

    n_ref, n_hit = len(ref), sum(hit)
    low = [c for c in cues if c["match"] < LOW_MATCH]
    rep = [
        f"# {title}（{stem}）",
        f"音频 {audio_name}",
        f"口音模式 {accent}",
        f"文稿读音 {n_ref} 字，原始识别 {len(full_units)} 字，有效区间 {len(trimmed_units)} 字；"
        f"锚点 {n_hit} 字（{n_hit / n_ref:.1%}），其余按锚点间识别字摊开或贴近锚点",
        f"字幕 {len(cues)} 条，锚点比例 < {LOW_MATCH:.0%} 的 {len(low)} 条，按录音位置挪动的句子 {len(moves)} 句",
    ]
    for nt in notes:
        rep.append(f"说明：{nt}")

    rep += ["", "## 无稿开头/结尾开示裁剪"]
    if trim_info["head"]:
        h = trim_info["head"]
        rep += [
            f"开头裁剪：{ts(h['start_ms'])} --> {ts(h['end_ms'])}（时长 {h['dur_s']:.1f}s，{h['units']} 识别字）",
            f"    前60字：{h['first60']}",
            f"    后60字：{h['last60']}",
        ]
    else:
        rep.append("开头裁剪：无")

    if trim_info["tail"]:
        t = trim_info["tail"]
        rep += [
            f"结尾裁剪：{ts(t['start_ms'])} --> {ts(t['end_ms'])}（时长 {t['dur_s']:.1f}s，{t['units']} 识别字）",
            f"    前60字：{t['first60']}",
            f"    后60字：{t['last60']}",
        ]
    else:
        rep.append("结尾裁剪：无")

    rep += ["", "## 录音顺序与文稿不同、已按录音位置放置的句子"]
    rep += [f"{ts(t)}  {s}" for t, s in moves]
    rep += ["", f"## 没有朗读、不出字幕的文稿（{len(dropped)} 行）"] + dropped
    rep += ["", "## 低匹配字幕条（时间可能不准，建议抽查）"]
    rep += [f"{ts(c['start'])}  {c['match']:.0%}  {c['text']}" for c in low]
    rep += ["", f"## 文稿与录音出入较大处（文稿连续 ≥{DIFF_REPORT} 字对不上，或录音连续 ≥{DIFF_HEARD} 字文稿里没有）"]
    for t, doc, said in diffs:
        rep += [f"{ts(t)}", f"    文稿：{doc.replace(chr(10), ' ') or '（无）'}", f"    录音：{said or '（无）'}"]

    if homophones:
        def is_homo(k):
            r = text[ref[k][0]]
            h = trimmed_units[link[k]][3] if hit[k] else None
            return (
                h and h != r and not r.isdigit()
                and not {r, h} <= set("他她它")
                and not {r, h} <= set("的地得")
                and not {r, h} <= set("那哪")
            )

        rep += ["", "## 同音异字（文稿 → 识别），可能是文稿错字，也可能是识别用字不同或口音"]
        k = 0
        while k < n_ref:
            if is_homo(k):
                j = k
                while j < n_ref and is_homo(j):
                    j += 1
                ctx = text[max(0, ref[k][0] - 8):ref[j - 1][0] + 9].replace("\n", " ")
                r = "".join(text[ref[m][0]] for m in range(k, j))
                h = "".join(trimmed_units[link[m]][3] for m in range(k, j))
                rep.append(f"{ts(times[k][0])}  {r} → {h}    …{ctx}…")
                k = j
            else:
                k += 1

    (out_dir / "report").mkdir(parents=True, exist_ok=True)
    (out_dir / "report" / f"{stem}.report.txt").write_text("\n".join(rep) + "\n", "utf-8")
    return {
        "name": audio_name,
        "hit": n_hit / n_ref if n_ref else 0.0,
        "cues": len(cues),
        "low": len(low),
        "moves": len(moves),
        "diffs": len(diffs),
        "head_s": trim_info["head"]["dur_s"] if trim_info["head"] else 0.0,
        "tail_s": trim_info["tail"]["dur_s"] if trim_info["tail"] else 0.0,
    }


def _init_worker(threads):
    for var in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
        os.environ[var] = str(threads)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--md", type=Path, default=DEFAULT_MD, help="含顶部课程表的 md 文稿")
    ap.add_argument("--lessons", default="1-53", help="课次范围，如 1-53 或 1,5,43")
    ap.add_argument("--only", help="只处理音频名或标题包含此字符串的课次")
    ap.add_argument("--audio-dir", type=Path, default=ROOT / "subtitles" / "audio" / "s3-ydw3-smwc", help="本地音频目录")
    ap.add_argument("--out", type=Path, help="SRT 与报告输出目录，默认 subtitles/srt/<md名>")
    ap.add_argument("--asr-dir", type=Path, default=ASR_DIR, help="ASR 缓存目录，默认 subtitles/asr")
    ap.add_argument("--device", choices=["auto", "xpu", "cpu"], default="auto", help="ASR 设备")
    ap.add_argument("--accent", choices=["sichuan", "base", "none"], default="sichuan", help="拼音模糊音模式")
    ap.add_argument("--cpu-limit", type=float, default=80.0, help="CPU 总占用上限百分比（Windows，0 表示不限）")
    ap.add_argument("--skip-missing", action="store_true", help="跳过尚未下载完成的音频")
    ap.add_argument("--align-only", action="store_true", help="只做对齐，若 ASR JSON 缺失则跳过")
    ap.add_argument("--workers", type=int, default=1, help="多进程 CPU 对齐并发数（上限 6）")
    ap.add_argument("--homophones", action="store_true", help="报告里列出同音异字")
    ap.add_argument("--drop-unread", action="store_true", help="整行对不上的不出字幕")
    ap.add_argument("--parse-only", action="store_true", help="仅测试解析课程表与正文并打印摘要")
    args = ap.parse_args()

    md_path = args.md if args.md.is_absolute() else (Path.cwd() / args.md)
    if not md_path.exists():
        md_path = ROOT / args.md
    if not md_path.exists():
        ap.error(f"找不到文稿：{args.md}")

    wanted = parse_lessons_arg(args.lessons)
    all_lessons = parse_md_lessons(md_path)
    todo = [
        item for item in all_lessons
        if item[0] in wanted and (not args.only or args.only in item[1] or args.only in item[2] or args.only == str(item[0]))
    ]
    if not todo:
        ap.error("没有匹配的课次")

    if args.parse_only:
        print(f"解析完成：{len(todo)} 课（文稿 {md_path}）")
        for num, fname, title, text, notes in todo:
            extra = f" | {'; '.join(notes)}" if notes else ""
            print(f"  第{num:02d}课 -> {fname} ({len(text)} 字, {len(text.splitlines())} 段){extra}")
        return

    if args.cpu_limit and args.cpu_limit > 0:
        global _threads, _job
        _job = limit_cpu(args.cpu_limit)
        _threads = max(1, int((os.cpu_count() or 4) * args.cpu_limit / 100))
        _init_worker(_threads)
        print(f"CPU 上限 {args.cpu_limit:g}%，总线程上限 {_threads}", flush=True)

    out_dir = args.out or (SRT_DIR / md_path.stem)
    asr_dir = args.asr_dir
    workers = max(1, min(args.workers, 6))
    if args.cpu_limit and args.cpu_limit > 0:
        workers = min(workers, max(1, int((os.cpu_count() or 4) * args.cpu_limit / 100)))

    ready_items = []
    for num, fname, title, text, notes in todo:
        stem = Path(fname).stem
        audio_path = args.audio_dir / fname
        cache = asr_dir / f"{stem}.json"

        if args.align_only:
            if not cache.exists():
                print(f"跳过（无 ASR 缓存）{fname}", flush=True)
                continue
        else:
            if not cache.exists():
                if not audio_path.exists() or audio_path.stat().st_size == 0:
                    if args.skip_missing:
                        print(f"跳过（无音频）{fname}", flush=True)
                        continue
                    ap.error(f"缺少音频文件：{audio_path}")
                asr(audio_path, cache, args.device)

        ready_items.append((
            num, fname, title, text, notes, audio_path, out_dir, asr_dir,
            args.accent, args.homophones, args.drop_unread,
        ))

    if not ready_items:
        print("没有可对齐的课次。", flush=True)
        return

    def print_result(r):
        trim_msg = ""
        if r["head_s"] > 0 or r["tail_s"] > 0:
            trim_msg = f"  裁剪[头{r['head_s']:.1f}s/尾{r['tail_s']:.1f}s]"
        print(
            f"{r['name']}: 锚点 {r['hit']:.1%}  字幕 {r['cues']} 条  低匹配 {r['low']}  "
            f"挪位 {r['moves']} 句  出入较大 {r['diffs']} 处{trim_msg}",
            flush=True,
        )

    if workers > 1 and len(ready_items) > 1:
        per_worker_threads = max(1, (_threads or 4) // workers)
        print(f"多进程对齐：{len(ready_items)} 课，并发 {workers}，单进程 {per_worker_threads} 线程", flush=True)
        with concurrent.futures.ProcessPoolExecutor(
            max_workers=workers,
            initializer=_init_worker,
            initargs=(per_worker_threads,),
        ) as ex:
            for r in ex.map(align_and_write, ready_items):
                print_result(r)
    else:
        for item in ready_items:
            print_result(align_and_write(item))


if __name__ == "__main__":
    main()
