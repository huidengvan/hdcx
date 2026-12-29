#!/usr/bin/env python3
"""
将讲记 Markdown、SRT 字幕与 MP3 音频打包为 EPUB 3 音频同步有声书
（EPUB 3 Media Overlays / SMIL）。

用法：
  python scripts/build_audio_epub.py \
      --md refs/xmfw/s3/s3-ydw6-jtly.md \
      --out "out/前行引导文六·解脱利益（音频同步）.epub"

依赖：ffprobe 在 PATH 中；生成封面需要 Pillow。
"""

import argparse
import html
import io
import os
import re
import subprocess
import sys
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parent.parent

MP3_LINE = re.compile(r"^[-*+]\s+\[([^\]]*)\]\((https?://[^)]+\.mp3)\)", re.I)
HEADING_LINE = re.compile(r"^(#{1,6})\s+(.*)$")
SECTION_AUDIO = re.compile(r"<[A-Za-z][A-Za-z0-9]*\b[^>]*/>", re.S)
SKIP_LINE = re.compile(
    r"^(?:import\s|\[\^[^\]]*\]:|\[\d+\]|"
    r"(?:[-*+]\s+)?\[[^\]]*\]\([^)]*\)(?:\s+\d+(?:\.\d+)?[KMGkmg]?)?\s*$|[-*_]{3,}\s*$)"
)
PUNCT_RE = re.compile(r"[\s，。！？；：、…“”‘’「」『』（）()《》〈〉—\-·.,!?;:'\"\[\]【】*#]")
SENTENCE_PUNCT = re.compile(r"[，。；：！？、,.;:!?]")
TRAILING_PUNCT = set("，。！？；：、…—·,.;:!?\"'”’」』）》】) \u3000")

# 与 align_lecture_srt.py 保持一致的标点/空白规范化
def norm_text(s):
    return PUNCT_RE.sub("", s)


def xml_escape(s):
    return html.escape(s, quote=False)


def attr_escape(s):
    return html.escape(s, quote=True)


def parse_srt(path):
    raw = path.read_text(encoding="utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    cues = []
    for block in re.split(r"\n\s*\n+", raw.strip()):
        lines = block.strip().splitlines()
        if len(lines) < 3:
            continue
        m = re.search(r"(\d+):(\d+):(\d+)[,.](\d+)\s*-->\s*(\d+):(\d+):(\d+)[,.](\d+)", lines[1])
        if not m:
            continue
        h1, m1, s1, ms1, h2, m2, s2, ms2 = map(int, m.groups())
        start_ms = ((h1 * 60 + m1) * 60 + s1) * 1000 + ms1
        end_ms = ((h2 * 60 + m2) * 60 + s2) * 1000 + ms2
        text = "".join(lines[2:]).strip()
        if text:
            cues.append({"start_ms": start_ms, "end_ms": end_ms, "text": text})
    return cues


def ffprobe_duration_ms(audio_path):
    try:
        out = subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(audio_path),
            ],
            stderr=subprocess.STDOUT,
            text=True,
        ).strip()
        return int(round(float(out) * 1000))
    except Exception as exc:
        raise RuntimeError(f"无法读取音频时长（需要 ffprobe）：{audio_path}: {exc}") from exc


def ms_to_smil(ms):
    ms = max(0, int(ms))
    h, rem = divmod(ms, 3600_000)
    m, rem = divmod(rem, 60_000)
    s, milli = divmod(rem, 1000)
    return f"{h}:{m:02d}:{s:02d}.{milli:03d}"


def ms_to_text(ms):
    total_s = int(round(ms / 1000))
    h, rem = divmod(total_s, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}小时{m:02d}分{s:02d}秒"
    return f"{m}分{s:02d}秒"


def parse_inline_runs(text):
    """解析 **粗体**，保留样式信息；返回 [(文本, 是否粗体)]。"""
    runs = []
    pos = 0
    for m in re.finditer(r"\*\*(.+?)\*\*", text):
        if m.start() > pos:
            runs.append((text[pos : m.start()], False))
        runs.append((m.group(1), True))
        pos = m.end()
    if pos < len(text):
        runs.append((text[pos:], False))
    return [(t, b) for t, b in runs if t]


def clean_inline_line(line):
    s = line.strip()
    s = s.replace("__", "")
    s = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", s)
    s = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", s)
    s = re.sub(r"\[\d+\]|\[\^[^\]]*\]", "", s)
    s = re.sub(r"<[^>]+>", "", s)
    s = re.sub(r"^(?:>\s*|[-*+]\s+)", "", s)
    return s.strip()


def parse_lessons(md_text, md_path, srt_dir, audio_dir):
    lines = md_text.splitlines()
    entries = []
    for i, line in enumerate(lines):
        m = MP3_LINE.match(line.strip())
        if not m:
            continue
        fname = unquote(m.group(2).rsplit("/", 1)[-1]).strip()
        hdr_idx = i
        j = i - 1
        while j >= 0:
            s = lines[j].strip()
            if not s:
                j -= 1
                continue
            if re.match(r"^[-*+]\s+\[[^\]]*\]\([^)]+\)(?:\s+\S+)?$", s):
                hdr_idx = j
                j -= 1
                continue
            if re.match(r"^#{1,2}\s+", s):
                hdr_idx = j
            break
        title = lines[hdr_idx].lstrip("#").strip() if re.match(r"^#{1,2}\s+", lines[hdr_idx].strip()) else Path(fname).stem
        entries.append({"fname": fname, "title": title, "mp3_idx": i, "hdr_idx": hdr_idx})

    lessons = []
    for idx, entry in enumerate(entries):
        start = entry["mp3_idx"] + 1
        end = entries[idx + 1]["hdr_idx"] if idx + 1 < len(entries) else len(lines)
        raw_original = "\n".join(lines[start:end])
        am = re.search(r'<SectionAudio\b[^>]*\btitle="([^"]+)"', raw_original, re.S)
        audio_title = html.unescape(am.group(1)) if am else ""
        raw = SECTION_AUDIO.sub("", raw_original)
        blocks = []
        in_questions = False
        for raw_line in raw.splitlines():
            line = raw_line.strip()
            if not line or SKIP_LINE.match(line):
                continue
            hm = HEADING_LINE.match(line)
            if hm:
                level = len(hm.group(1))
                text = clean_inline_line(hm.group(2))
                if not text:
                    continue
                blocks.append(
                    {
                        "kind": "heading",
                        "level": level,
                        "text": text,
                        "runs": [(text, False)],
                        "audio": not in_questions,
                    }
                )
                continue
            if line == "思考题":
                in_questions = True
            text_line = clean_inline_line(line)
            if not text_line:
                continue
            runs = parse_inline_runs(text_line)
            plain = "".join(t for t, _ in runs)
            if not plain.strip():
                continue
            all_bold = all(b for t, b in runs if t.strip())
            kind = "quote" if all_bold else "p"
            if not all_bold and len(plain) <= 28 and not SENTENCE_PUNCT.search(plain):
                kind = "minor"
            blocks.append(
                {
                    "kind": kind,
                    "text": plain,
                    "runs": [(t, False) for t, _ in runs] if all_bold else runs,
                    "all_bold": all_bold,
                    "audio": not in_questions,
                }
            )

        srt_path = srt_dir / Path(entry["fname"]).with_suffix(".srt").name
        audio_path = audio_dir / entry["fname"]
        if not srt_path.exists():
            raise FileNotFoundError(f"缺少字幕：{srt_path}")
        if not audio_path.exists():
            raise FileNotFoundError(f"缺少音频：{audio_path}")

        cues = parse_srt(srt_path)
        audio_ms = ffprobe_duration_ms(audio_path)

        # 按规范化字符流把 SRT 字幕条精确映射到 Markdown 段落字符区间
        norm_blocks = []
        stream = []  # (norm_char, block_idx, local_idx)
        for bi, block in enumerate(blocks):
            if not block["audio"]:
                continue
            plain = "".join(t for t, _ in block["runs"])
            # 与清理后的正文对应（SRT 直接来自清理稿）
            block["plain"] = plain
            for li, ch in enumerate(plain):
                if norm_text(ch):
                    stream.append((ch, bi, li))
        stream_text = "".join(x[0] for x in stream)

        pos = 0
        mapped = []
        for ci, cue in enumerate(cues, 1):
            nc = norm_text(cue["text"])
            if not nc:
                raise ValueError(f"{srt_path.name} 第 {ci} 条字幕规范化后为空")
            if stream_text[pos : pos + len(nc)] != nc:
                snippet = stream_text[pos : pos + len(nc) + 20]
                raise ValueError(
                    f"{srt_path.name} 第 {ci} 条字幕无法与文稿对齐：\n"
                    f"  字幕：{cue['text']}\n  文稿流：{snippet[:80]}"
                )
            b0, l0 = stream[pos][1], stream[pos][2]
            b1, l1 = stream[pos + len(nc) - 1][1], stream[pos + len(nc) - 1][2]
            if b0 != b1:
                raise ValueError(f"{srt_path.name} 第 {ci} 条字幕跨越多个段落：{cue['text']}")
            mapped.append(
                {
                    "id": f"c{ci}",
                    "block_idx": b0,
                    "local_start": l0,
                    "local_end": l1 + 1,
                    "start_ms": cue["start_ms"],
                    "end_ms": cue["end_ms"],
                    "text": cue["text"],
                }
            )
            pos += len(nc)
        if pos != len(stream_text):
            rest = stream_text[pos:]
            raise ValueError(f"{srt_path.name} 有 {len(rest)} 个文稿字未被字幕覆盖：{rest[:80]}")

        block_cues = {}
        for cue in mapped:
            block_cues.setdefault(cue["block_idx"], []).append(cue)
        for bi, blist in block_cues.items():
            blist.sort(key=lambda c: c["local_start"])
            prev_end = -1
            for c in blist:
                if c["local_start"] < prev_end:
                    raise ValueError(f"{srt_path.name} 字幕区间重叠：{c['text']}")
                prev_end = c["local_end"]
            # 把紧随其后的句读、右引号等收进当前字幕区间，高亮更自然
            plain = blocks[bi].get("plain", "")
            for ci, c in enumerate(blist):
                limit = blist[ci + 1]["local_start"] if ci + 1 < len(blist) else len(plain)
                end = c["local_end"]
                while end < limit and plain[end] in TRAILING_PUNCT:
                    end += 1
                c["local_end"] = end

        lesson = {
            "num": idx + 1,
            "fname": entry["fname"],
            "md_title": entry["title"],
            "title": audio_title or entry["title"],
            "blocks": blocks,
            "cues": mapped,
            "block_cues": block_cues,
            "audio_path": audio_path,
            "audio_ms": audio_ms,
            "norm_chars": len(stream_text),
        }
        lessons.append(lesson)
    return lessons


def render_block_html(block, cue_list, heading_id_fn=None):
    """渲染单个正文块；带字幕的块将字幕区间包成 <span id="cN">，保留粗体嵌套。"""
    if block["kind"] == "heading":
        level = min(6, max(2, block["level"]))
        text = xml_escape(block["text"])
        hid = f' id="{heading_id_fn(block)}"' if heading_id_fn else ""
        # 标题中也可能包含字幕区间，统一按带 cue 的流式渲染
        inner = render_runs_with_cues(block, cue_list, flat_bold=True)
        return f"<h{level}{hid}>{inner}</h{level}>"

    if block["kind"] == "quote":
        tag_open = '<p class="quote">'
        tag_close = "</p>"
    elif block["kind"] == "minor":
        tag_open = '<p class="minor-heading">'
        tag_close = "</p>"
    else:
        tag_open = "<p>"
        tag_close = "</p>"
    inner = render_runs_with_cues(block, cue_list, flat_bold=block["kind"] == "quote")
    return f"{tag_open}{inner}{tag_close}"


def render_runs_with_cues(block, cue_list, flat_bold=False):
    runs = block["runs"]
    chars = []  # (char, bold, local_idx)
    local = 0
    for text, bold in runs:
        for ch in text:
            chars.append((ch, bool(bold) and not flat_bold, local))
            local += 1
    if not chars:
        return ""

    # 构造分段边界：粗体变化 + cue 起止
    cue_at = {}
    for cue in cue_list:
        cue_at.setdefault(cue["local_start"], []).append(("start", cue))
        cue_at.setdefault(cue["local_end"], []).append(("end", cue))

    out = []
    span_open = None
    strong_open = False
    cur_bold = bool(chars[0][1])
    i = 0
    n = len(chars)
    cursor = 0
    edges = sorted(set([0, n] + [c["local_start"] for c in cue_list] + [c["local_end"] for c in cue_list]))
    cues_by_pos = {c["local_start"]: c for c in cue_list}
    end_positions = {c["local_end"] for c in cue_list}

    for seg_i in range(len(edges) - 1):
        a, b = edges[seg_i], edges[seg_i + 1]
        if a >= b:
            continue
        # 处理在 a 处结束/开始的 cue
        if span_open is not None and a in end_positions:
            if strong_open:
                out.append("</strong>")
                strong_open = False
            out.append("</span>")
            span_open = None
        if a in cues_by_pos:
            if span_open is not None:
                if strong_open:
                    out.append("</strong>")
                    strong_open = False
                out.append("</span>")
            cue = cues_by_pos[a]
            out.append(f'<span id="{attr_escape(cue["id"])}">')
            span_open = cue["id"]

        # 输出段落 [a,b)，按粗体切分
        p = a
        while p < b:
            bold = chars[p][1]
            q = p
            while q < b and chars[q][1] == bold:
                q += 1
            if bold != strong_open:
                out.append("<strong>" if bold else "</strong>")
                strong_open = bold
            text = "".join(c[0] for c in chars[p:q])
            out.append(xml_escape(text))
            p = q

    if span_open is not None:
        if strong_open:
            out.append("</strong>")
        out.append("</span>")
    elif strong_open:
        out.append("</strong>")
    return "".join(out)


CSS = """@charset "UTF-8";

html {
  -epub-writing-mode: horizontal-tb;
}
body {
  font-family: "Songti SC", "Noto Serif CJK SC", "Source Han Serif SC", "SimSun", serif;
  line-height: 1.9;
  margin: 0 auto;
  padding: 1.2em 1.35em 2em;
  max-width: 42em;
  color: #231f1a;
  background: #fffdf8;
  text-align: justify;
  word-break: break-word;
}
h1, h2, h3, h4, h5, h6 {
  font-family: "PingFang SC", "Noto Sans CJK SC", "Microsoft YaHei", sans-serif;
  line-height: 1.45;
  color: #5a1f1f;
  font-weight: 700;
  text-align: left;
  page-break-after: avoid;
}
h1 {
  font-size: 1.55em;
  margin: 0.2em 0 0.25em;
  padding-bottom: 0.45em;
  border-bottom: 2px solid #b58b4a;
  letter-spacing: 0.03em;
}
h2 { font-size: 1.28em; margin: 1.55em 0 0.65em; }
h3 { font-size: 1.12em; margin: 1.3em 0 0.55em; }
h4, h5, h6 { font-size: 1.02em; margin: 1.15em 0 0.45em; }
p { margin: 0.62em 0; text-indent: 2em; }
p.byline {
  text-indent: 0;
  text-align: left;
  color: #7a5a32;
  font-size: 0.92em;
  margin: 0 0 1.5em;
  letter-spacing: 0.04em;
}
p.quote {
  text-indent: 2em;
  font-weight: 600;
  color: #4a1a1a;
  background: #fbf4e6;
  border-left: 3px solid #c59a55;
  padding: 0.55em 0.85em;
  margin: 0.9em 0;
  border-radius: 2px;
}
p.minor-heading {
  text-indent: 0;
  font-family: "PingFang SC", "Noto Sans CJK SC", "Microsoft YaHei", sans-serif;
  font-weight: 700;
  color: #6b3a1a;
  margin: 1.15em 0 0.35em;
  font-size: 1.02em;
}
strong { font-weight: 700; }

/* EPUB 3 Media Overlays 朗读高亮 */
.mo-active,
[class~="-epub-media-overlay-active"] {
  background-color: #ffe7a3;
  border-radius: 0.18em;
  box-decoration-break: clone;
  -webkit-box-decoration-break: clone;
}
.mo-playing {
  /* 播放状态类：正文朗读中，保持版式稳定 */
}
section.chapter { margin: 0; }

/* 封面页 */
body.cover-page {
  margin: 0;
  padding: 0;
  max-width: none;
  background: #2e1010;
}
div.cover {
  margin: 0;
  padding: 0;
  width: 100%;
  height: 100vh;
  text-align: center;
}
div.cover img {
  display: block;
  width: 100%;
  height: 100vh;
  max-width: none;
  object-fit: contain;
}

/* 书名页 */
body.title-page { padding-top: 2.2em; }
div.book-title-block {
  border: 1px solid #c9aa72;
  border-radius: 6px;
  padding: 1.8em 1.4em;
  background: linear-gradient(180deg, #fffaf0 0%, #fbf4e6 100%);
}
div.book-title-block .series {
  font-size: 0.88em;
  color: #8a621f;
  letter-spacing: 0.08em;
  margin-bottom: 0.8em;
}
div.book-title-block h1 {
  border: none;
  font-size: 1.9em;
  text-align: center;
  margin: 0.3em 0 0.2em;
  color: #4f1717;
}
div.book-title-block .subtitle {
  text-align: center;
  color: #6e4a22;
  margin: 0.2em 0 1.2em;
  font-size: 1.05em;
}
div.book-title-block .lecturer {
  text-align: center;
  font-size: 1.08em;
  margin: 1.3em 0 0.4em;
  color: #3c2b1c;
}
div.book-title-block .meta {
  text-align: center;
  font-size: 0.88em;
  color: #7d6a54;
  text-indent: 0;
  margin: 0.3em 0;
}
div.book-title-block .notice {
  margin-top: 1.6em;
  font-size: 0.86em;
  color: #7a6850;
  text-indent: 0;
  line-height: 1.75;
  border-top: 1px dashed #d3b98a;
  padding-top: 0.9em;
}
ol.lesson-list { padding-left: 1.5em; }
ol.lesson-list li { margin: 0.35em 0; }
a { color: #6d2e1a; text-decoration: none; }

/* 目录页 */
body.nav-page h1 { margin-bottom: 0.9em; }
nav#toc ol { list-style: none; padding-left: 0; }
nav#toc > ol > li {
  margin: 1em 0 0.3em;
  font-weight: 700;
  font-size: 1.06em;
}
nav#toc > ol > li > a { color: #5a1f1f; }
nav#toc ol ol { padding-left: 1.4em; margin: 0.35em 0; }
nav#toc ol ol li { font-weight: 400; font-size: 0.95em; margin: 0.22em 0; }
"""

CONTAINER_XML = """<?xml version="1.0" encoding="UTF-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="OEBPS/package.opf" media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>
"""


def make_xhtml(title, body_content, body_class="", extra_body_attrs=""):
    cls = f' class="{body_class}"' if body_class else ""
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="zh-CN" lang="zh-CN">
<head>
  <meta charset="UTF-8"/>
  <title>{xml_escape(title)}</title>
  <link rel="stylesheet" type="text/css" href="css/book.css"/>
</head>
<body{cls} {extra_body_attrs}>
{body_content}
</body>
</html>
"""


def make_cover_image(out_path, cover_top, title_line1, title_line2, cover_sub, lecturer, lesson_count):
    try:
        from PIL import Image, ImageDraw, ImageFont
    except Exception as exc:
        raise RuntimeError("生成封面需要 Pillow（pip install pillow）") from exc

    W, H = 1600, 2400
    img = Image.new("RGB", (W, H), (46, 16, 16))
    draw = ImageDraw.Draw(img)

    # 竖直渐变背景
    top = (78, 25, 25)
    bottom = (34, 12, 14)
    for y in range(H):
        t = y / (H - 1)
        color = tuple(int(top[i] * (1 - t) + bottom[i] * t) for i in range(3))
        draw.line([(0, y), (W, y)], fill=color)

    # 金色双线框与角饰
    gold = (207, 168, 102)
    gold_dim = (150, 116, 66)
    draw.rectangle([92, 92, W - 92, H - 92], outline=gold, width=4)
    draw.rectangle([118, 118, W - 118, H - 118], outline=gold_dim, width=2)
    for cx, cy, sx, sy in [(118, 118, 1, 1), (W - 118, 118, -1, 1), (118, H - 118, 1, -1), (W - 118, H - 118, -1, -1)]:
        draw.line([(cx, cy), (cx + 90 * sx, cy)], fill=gold, width=5)
        draw.line([(cx, cy), (cx, cy + 90 * sy)], fill=gold, width=5)

    # 中央圆相光晕
    for r in range(780, 180, -8):
        alpha_color = (
            int(84 + (780 - r) * 0.03),
            int(30 + (780 - r) * 0.012),
            int(28 + (780 - r) * 0.010),
        )
        draw.ellipse([W // 2 - r, 960 - r, W // 2 + r, 960 + r], outline=alpha_color, width=2)

    font_bold = r"C:\Windows\Fonts\msyhbd.ttc"
    font_regular = r"C:\Windows\Fonts\msyh.ttc"
    font_kaiti = r"C:\Windows\Fonts\STKAITI.TTF"
    f_series = ImageFont.truetype(font_regular, 54)
    f_title = ImageFont.truetype(font_kaiti, 184)
    f_title2 = ImageFont.truetype(font_bold, 132)
    f_sub = ImageFont.truetype(font_regular, 56)
    f_lect = ImageFont.truetype(font_regular, 58)
    f_small = ImageFont.truetype(font_regular, 42)

    def centered(text, y, font, fill=(245, 231, 201)):
        bbox = draw.textbbox((0, 0), text, font=font)
        w = bbox[2] - bbox[0]
        draw.text(((W - w) / 2, y), text, font=font, fill=fill)

    centered(cover_top, 410, f_series, (217, 190, 142))
    draw.line([(460, 520), (W - 460, 520)], fill=gold_dim, width=2)
    centered(title_line1, 600, f_title, (250, 236, 204))
    centered(title_line2, 880, f_title2, (250, 236, 204))
    draw.line([(520, 1110), (W - 520, 1110)], fill=gold, width=2)
    centered(cover_sub, 1175, f_sub, (221, 198, 158))
    centered(f"共 {lesson_count:02d} 课", 1290, f_sub, (221, 198, 158))
    centered(lecturer, 1600, f_lect, (247, 229, 194))
    centered("讲解音频 · 完整文稿", 1690, f_small, (198, 167, 121))
    centered("EPUB 3 音频同步有声书", 2100, f_small, (198, 167, 121))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, format="JPEG", quality=88, optimize=True)


PROFILES = {
    "s2-sxyd5-jtly": {
        "title_main": "实修引导讲记五·解脱利益",
        "title_full": "系列二·大圆满龙钦宁提前行实修引导讲记五：解脱利益（2024）",
        "subtitle": "大圆满龙钦宁提前行实修引导 · 2024",
        "series_name": "系列二·大圆满龙钦宁提前行实修引导",
        "cover_top": "大圆满龙钦宁提前行实修引导",
        "cover_line1": "实修引导讲记五",
        "cover_line2": "解脱利益",
        "cover_sub": "2024",
        "out_name": "实修引导讲记五·解脱利益（音频同步）.epub",
    },
    "s3-ydw6-jtly": {
        "title_main": "前行引导文六·解脱利益",
        "title_full": "大圆满龙钦宁体前行引导文·普贤上师言教讲记六：解脱利益",
        "subtitle": "大圆满龙钦宁体前行引导文 · 普贤上师言教讲记六",
        "series_name": "系列三·大圆满龙钦宁体前行引导文",
        "cover_top": "大圆满龙钦宁体前行引导文",
        "cover_line1": "前行引导文六",
        "cover_line2": "解脱利益",
        "cover_sub": "普贤上师言教讲记六",
        "out_name": "前行引导文六·解脱利益（音频同步）.epub",
    },
    "s4-zsxs11-qxbwl-07jtly": {
        "title_main": "前行备忘录07·解脱利益",
        "title_full": "大圆满龙钦宁体前行引导文·前行备忘录07：解脱利益",
        "subtitle": "大圆满龙钦宁体前行引导文 · 前行备忘录07",
        "series_name": "系列四·前行备忘录",
        "cover_top": "大圆满龙钦宁体前行引导文",
        "cover_line1": "前行备忘录",
        "cover_line2": "解脱利益",
        "cover_sub": "07",
        "asset_dir": "s4-zsxs11-qxbwl-jtly",
        "out_name": "前行备忘录07·解脱利益（音频同步）.epub",
    },
}


def get_profile(md_stem):
    if md_stem in PROFILES:
        return PROFILES[md_stem]
    return {
        "title_main": md_stem,
        "title_full": md_stem,
        "subtitle": "",
        "series_name": "大圆满龙钦宁体前行引导文",
        "cover_top": "大圆满龙钦宁体前行引导文",
        "cover_line1": md_stem,
        "cover_line2": "",
        "cover_sub": "",
        "out_name": f"{md_stem}（音频同步）.epub",
    }


def build_epub(lessons, md_path=None, out_path=None, profile=None):
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    profile = profile or get_profile(md_path.stem if md_path else "s3-ydw6-jtly")
    title_main = profile["title_main"]
    title_full = profile["title_full"]
    subtitle = profile["subtitle"]
    lecturer = "益西彭措堪布"
    series_name = profile["series_name"]

    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    book_uid = "urn:uuid:" + str(uuid.uuid5(uuid.NAMESPACE_URL, f"https://hdcx/{md_path.name if md_path else 's3-ydw6-jtly'}"))
    total_ms = sum(lesson["audio_ms"] for lesson in lessons)
    total_cues = sum(len(lesson["cues"]) for lesson in lessons)

    # 构建各课 XHTML 与 SMIL
    xhtml_docs = {}
    smil_docs = {}
    toc_entries = []
    for lesson in lessons:
        num = lesson["num"]
        lid = f"lesson{num:02d}"
        doc_name = f"{lid}.xhtml"
        smil_name = f"{lid}.smil"

        # 为标题分配固定 id
        heading_ids = {}
        hcount = 0
        for bi, block in enumerate(lesson["blocks"]):
            if block["kind"] == "heading":
                hcount += 1
                heading_ids[bi] = f"h{num:02d}-{hcount:02d}"
        lesson["heading_ids"] = heading_ids

        body_parts = [
            f'<section class="chapter" id="{lid}" epub:type="chapter" aria-labelledby="title-{lid}">',
            f'<h1 id="title-{lid}">{xml_escape(lesson["title"])}</h1>',
            f'<p class="byline">{xml_escape(lecturer)} 讲解 · 音频时长 {ms_to_text(lesson["audio_ms"])}</p>',
        ]
        toc_sub = []
        for bi, block in enumerate(lesson["blocks"]):
            cue_list = lesson["block_cues"].get(bi, [])
            if block["kind"] == "heading":
                hid = heading_ids[bi]
                rendered = render_block_html(block, cue_list, heading_id_fn=lambda b, hid=hid: hid)
                # 去掉 render_block_html 内部重复生成 heading id 的疑问，直接渲染
                body_parts.append(rendered)
                if 2 <= block["level"] <= 3:
                    toc_sub.append((hid, block["text"]))
            else:
                body_parts.append(render_block_html(block, cue_list))
        body_parts.append("</section>")
        xhtml_body = "\n".join(body_parts)
        xhtml_docs[doc_name] = make_xhtml(lesson["title"], xhtml_body, extra_body_attrs='epub:type="bodymatter"')

        toc_entries.append((lid, lesson["title"], toc_sub))

        # SMIL：字幕区间铺满整段音频（首条从 0 开始，末条到音频结尾，保证整段音频连续播放）
        smil_parts = [
            '<?xml version="1.0" encoding="UTF-8"?>',
            '<smil xmlns="http://www.w3.org/ns/SMIL" xmlns:epub="http://www.idpf.org/2007/ops" version="3.0">',
            "  <body>",
            f'    <seq id="seq{num:02d}" epub:textref="{doc_name}" epub:type="chapter">',
        ]
        cues = lesson["cues"]
        audio_rel = f"audio/{lesson['fname']}"
        for i, cue in enumerate(cues):
            clip_begin = 0 if i == 0 else cue["start_ms"]
            clip_end = cues[i + 1]["start_ms"] if i + 1 < len(cues) else lesson["audio_ms"]
            if clip_end < clip_begin:
                clip_end = clip_begin
            smil_parts.append(f'      <par id="par{num:02d}-{i + 1:03d}">')
            smil_parts.append(f'        <text src="{doc_name}#{cue["id"]}"/>')
            smil_parts.append(
                f'        <audio src="{attr_escape(audio_rel)}" clipBegin="{ms_to_smil(clip_begin)}" clipEnd="{ms_to_smil(clip_end)}"/>'
            )
            smil_parts.append("      </par>")
        smil_parts += ["    </seq>", "  </body>", "</smil>", ""]
        smil_docs[smil_name] = "\n".join(smil_parts)

    # 封面
    cover_img_path = out_path.parent / (out_path.stem + ".cover.jpg")
    make_cover_image(
        cover_img_path,
        profile["cover_top"],
        profile["cover_line1"],
        profile["cover_line2"],
        profile["cover_sub"],
        lecturer,
        len(lessons),
    )
    cover_xhtml = make_xhtml(
        "封面",
        f'<div class="cover"><img src="images/cover.jpg" alt="《{xml_escape(title_main)}》封面"/></div>',
        body_class="cover-page",
    )

    # 书名页
    lesson_list_html = "\n".join(
        f'<li><a href="lesson{n:02d}.xhtml">{xml_escape(l["title"])}</a></li>' for n, l in enumerate(lessons, 1)
    )
    title_body = f"""<div class="book-title-block">
  <p class="series">{xml_escape(series_name)}</p>
  <h1>{xml_escape(title_main)}</h1>
  <p class="subtitle">{xml_escape(subtitle)}</p>
  <p class="lecturer">{xml_escape(lecturer)} 讲解</p>
  <p class="meta">全 {len(lessons)} 课 · {len(lessons) and ms_to_text(total_ms)} · {total_cues} 条同步朗读字幕</p>
  <p class="meta">EPUB 3 · Media Overlays 音频同步有声书</p>
  <ol class="lesson-list">
{lesson_list_html}
  </ol>
  <p class="notice">本书包含完整讲记文稿与讲解录音，并按 EPUB 3 Media Overlays 规范提供逐句文本—音频同步。请使用支持媒体叠加的阅读器播放，例如 Apple Books、Thorium Reader、Readium 或部分支持 EPUB 3 的电子书设备；播放时当前朗读句会自动高亮。不支持媒体叠加的阅读器仍可正常阅读全部文稿。</p>
</div>"""
    title_xhtml = make_xhtml(title_main + " - 书名页", title_body, body_class="title-page")

    # 目录 nav
    toc_items = []
    for lid, lesson_title, subs in toc_entries:
        if subs:
            sub_items = "\n".join(
                f'          <li><a href="{lid}.xhtml#{hid}">{xml_escape(text)}</a></li>' for hid, text in subs
            )
            toc_items.append(
                f'      <li><a href="{lid}.xhtml">{xml_escape(lesson_title)}</a>\n        <ol>\n{sub_items}\n        </ol>\n      </li>'
            )
        else:
            toc_items.append(f'      <li><a href="{lid}.xhtml">{xml_escape(lesson_title)}</a></li>')
    nav_body = f"""<nav epub:type="toc" id="toc" role="doc-toc">
  <h1>目录</h1>
  <ol>
{chr(10).join(toc_items)}
  </ol>
</nav>
<nav epub:type="landmarks" id="landmarks" hidden="hidden">
  <h2>导览</h2>
  <ol>
    <li><a epub:type="cover" href="cover.xhtml">封面</a></li>
    <li><a epub:type="titlepage" href="titlepage.xhtml">书名页</a></li>
    <li><a epub:type="toc" href="nav.xhtml">目录</a></li>
    <li><a epub:type="bodymatter" href="lesson01.xhtml">正文</a></li>
  </ol>
</nav>"""
    nav_xhtml = make_xhtml("目录", nav_body, body_class="nav-page", extra_body_attrs='epub:type="frontmatter"')

    # package.opf
    meta_entries = [
        f'    <dc:identifier id="bookid">{xml_escape(book_uid)}</dc:identifier>',
        f"    <dc:title>{xml_escape(title_full)}</dc:title>",
        f'    <dc:creator id="creator">{xml_escape(lecturer)}</dc:creator>',
        '    <meta refines="#creator" property="role" scheme="marc:relators">nrt</meta>',
        "    <dc:language>zh-CN</dc:language>",
        f"    <dc:date>{now[:10]}</dc:date>",
        f"    <dc:description>{xml_escape(title_full)}（{'第01课' if len(lessons) == 1 else f'第01—{len(lessons):02d}课'}），含完整文稿与讲解音频，支持 EPUB 3 Media Overlays 文本—音频同步。</dc:description>",
        f'    <meta property="belongs-to-collection" id="series">{xml_escape(series_name)}</meta>',
        '    <meta refines="#series" property="collection-type">series</meta>',
        f'    <meta property="dcterms:modified">{now}</meta>',
        f'    <meta property="media:duration">{ms_to_smil(total_ms)}</meta>',
    ]
    for lesson in lessons:
        n = lesson["num"]
        meta_entries.append(
            f'    <meta property="media:duration" refines="#smil{n:02d}">{ms_to_smil(lesson["audio_ms"])}</meta>'
        )
    meta_entries += [
        f'    <meta property="media:narrator">{xml_escape(lecturer)}</meta>',
        '    <meta property="media:active-class">mo-active</meta>',
        '    <meta property="media:playback-active-class">mo-playing</meta>',
        '    <meta property="schema:accessMode">textual</meta>',
        '    <meta property="schema:accessMode">auditory</meta>',
        '    <meta property="schema:accessibilityFeature">synchronizedAudioText</meta>',
        '    <meta property="schema:accessibilityHazard">none</meta>',
        '    <meta property="schema:accessibilitySummary">完整中文文稿与讲解录音，按 EPUB 3 媒体叠加（SMIL）逐句同步，当前朗读文本自动高亮。</meta>',
        '    <meta property="rendition:layout">reflowable</meta>',
    ]

    manifest_entries = [
        '    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
        '    <item id="cover" href="cover.xhtml" media-type="application/xhtml+xml"/>',
        '    <item id="cover-image" href="images/cover.jpg" media-type="image/jpeg" properties="cover-image"/>',
        '    <item id="titlepage" href="titlepage.xhtml" media-type="application/xhtml+xml"/>',
        '    <item id="css" href="css/book.css" media-type="text/css"/>',
    ]
    for lesson in lessons:
        n = lesson["num"]
        manifest_entries.append(
            f'    <item id="lesson{n:02d}" href="lesson{n:02d}.xhtml" media-type="application/xhtml+xml" media-overlay="smil{n:02d}"/>'
        )
        manifest_entries.append(
            f'    <item id="smil{n:02d}" href="lesson{n:02d}.smil" media-type="application/smil+xml"/>'
        )
        manifest_entries.append(
            f'    <item id="audio{n:02d}" href="audio/{attr_escape(lesson["fname"])}" media-type="audio/mpeg"/>'
        )

    spine_entries = [
        '    <itemref idref="cover"/>',
        '    <itemref idref="titlepage"/>',
        '    <itemref idref="nav"/>',
    ]
    for lesson in lessons:
        n = lesson["num"]
        spine_entries.append(f'    <itemref idref="lesson{n:02d}"/>')

    opf = f"""<?xml version="1.0" encoding="UTF-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="bookid" xml:lang="zh-CN">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
{chr(10).join(meta_entries)}
  </metadata>
  <manifest>
{chr(10).join(manifest_entries)}
  </manifest>
  <spine>
{chr(10).join(spine_entries)}
  </spine>
</package>
"""

    # 写前做 XML 良构校验
    xml_docs = {
        "OEBPS/package.opf": opf,
        "OEBPS/nav.xhtml": nav_xhtml,
        "OEBPS/cover.xhtml": cover_xhtml,
        "OEBPS/titlepage.xhtml": title_xhtml,
        "OEBPS/css/book.css": None,
    }
    for name, content in xhtml_docs.items():
        xml_docs[f"OEBPS/{name}"] = content
    for name, content in smil_docs.items():
        xml_docs[f"OEBPS/{name}"] = content
    for name, content in xml_docs.items():
        if content is None:
            continue
        try:
            ET.fromstring(content)
        except ET.ParseError as exc:
            raise RuntimeError(f"生成的文件不是良构 XML：{name}: {exc}") from exc

    def write_text(zf, arcname, text):
        zi = zipfile.ZipInfo(arcname)
        zi.compress_type = zipfile.ZIP_DEFLATED
        zi.external_attr = 0o100644 << 16
        zf.writestr(zi, text.encode("utf-8"))

    with zipfile.ZipFile(out_path, "w", allowZip64=True) as zf:
        # mimetype 必须是第一个条目，且不压缩、无 extra field
        zi = zipfile.ZipInfo("mimetype")
        zi.compress_type = zipfile.ZIP_STORED
        zi.external_attr = 0o100644 << 16
        zf.writestr(zi, b"application/epub+zip")

        write_text(zf, "META-INF/container.xml", CONTAINER_XML)
        write_text(zf, "OEBPS/package.opf", opf)
        write_text(zf, "OEBPS/css/book.css", CSS)
        write_text(zf, "OEBPS/nav.xhtml", nav_xhtml)
        write_text(zf, "OEBPS/cover.xhtml", cover_xhtml)
        write_text(zf, "OEBPS/titlepage.xhtml", title_xhtml)
        for name, content in xhtml_docs.items():
            write_text(zf, f"OEBPS/{name}", content)
        for name, content in smil_docs.items():
            write_text(zf, f"OEBPS/{name}", content)

        # 封面图片
        zi = zipfile.ZipInfo("OEBPS/images/cover.jpg", date_time=datetime.now().timetuple()[:6])
        zi.compress_type = zipfile.ZIP_STORED
        zi.external_attr = 0o100644 << 16
        zf.writestr(zi, cover_img_path.read_bytes())

        # 音频（已压缩格式，直接存储，避免打包耗时）
        for lesson in lessons:
            zi = zipfile.ZipInfo(f"OEBPS/audio/{lesson['fname']}", date_time=datetime.fromtimestamp(lesson["audio_path"].stat().st_mtime).timetuple()[:6])
            zi.compress_type = zipfile.ZIP_STORED
            zi.external_attr = 0o100644 << 16
            zf.writestr(zi, lesson["audio_path"].read_bytes())

    # 删除临时封面图（保留可查看的封面？这里保留在输出目录同级供检查）
    return {
        "out_path": out_path,
        "cover_path": cover_img_path,
        "total_ms": total_ms,
        "total_cues": total_cues,
        "lessons": lessons,
    }


def main():
    ap = argparse.ArgumentParser(description="构建 EPUB 3 音频同步有声书")
    ap.add_argument("--md", default=str(ROOT / "refs" / "xmfw" / "s3" / "s3-ydw6-jtly.md"))
    ap.add_argument("--srt-dir", default=None, help="默认按 md 名在 subtitles/srt/<md stem> 下查找")
    ap.add_argument("--audio-dir", default=None, help="默认按 md 名在 subtitles/audio/<md stem> 下查找")
    ap.add_argument("--out", default=None, help="输出 .epub 路径")
    args = ap.parse_args()

    md_path = Path(args.md).resolve()
    stem = md_path.stem
    profile = get_profile(stem)
    asset_dir = profile.get("asset_dir", stem)
    srt_dir = Path(args.srt_dir).resolve() if args.srt_dir else ROOT / "subtitles" / "srt" / asset_dir
    audio_dir = Path(args.audio_dir).resolve() if args.audio_dir else ROOT / "subtitles" / "audio" / asset_dir
    out_path = Path(args.out).resolve() if args.out else ROOT / "out" / profile["out_name"]

    md_text = md_path.read_text(encoding="utf-8")
    lessons = parse_lessons(md_text, md_path, srt_dir, audio_dir)
    result = build_epub(lessons, md_path=md_path, out_path=out_path, profile=profile)
    size_mb = result["out_path"].stat().st_size / (1024 * 1024)
    print(f"已生成：{result['out_path']}")
    print(f"大小：{size_mb:.1f} MB")
    print(f"课数：{len(result['lessons'])}，同步字幕条数：{result['total_cues']}")
    print(f"总音频时长：{ms_to_text(result['total_ms'])}")
    for l in result["lessons"]:
        print(f"  第{l['num']:02d}课 {l['title']}：字幕 {len(l['cues'])} 条，音频 {ms_to_text(l['audio_ms'])}，提纲字数 {l['norm_chars']}")
    print(f"封面：{result['cover_path']}")


if __name__ == "__main__":
    main()
