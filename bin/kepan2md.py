#!/usr/bin/env python3

# 直接修改原文件
# python /home/zuokun/git-repos/hdcx/bin/kepan2md.py /home/zuokun/git-repos/hdcx/refs/xmfw/s2/s2-sxyd7-gy.md -i

import argparse
import re
from pathlib import Path

LEVELS = {
    c: min(i, 6)
    for i, c in enumerate("甲乙丙丁戊己庚辛壬癸", 1)
}

PATTERN = re.compile(
    r"^[ \t]*(?:#{1,6}[ \t]+)?"
    r"(?P<title>"
    r"(?P<stem>[甲乙丙丁戊己庚辛壬癸])"
    r"[零〇一二三四五六七八九十百千万两]+"
    r".*)$"
)


def convert(text):
    def replace(match):
        level = LEVELS[match.group("stem")]
        return "#" * level + " " + match.group("title")

    return "\n".join(
        PATTERN.sub(replace, line)
        for line in text.split("\n")
    )


def main():
    parser = argparse.ArgumentParser(
        description="Convert Chinese kepan to Markdown headings"
    )

    parser.add_argument("input", type=Path)
    parser.add_argument("-o", "--output", type=Path)
    parser.add_argument("-i", "--in-place", action="store_true")

    args = parser.parse_args()

    if args.in_place and args.output:
        parser.error("--in-place and --output are mutually exclusive")

    source = args.input

    target = (
        source if args.in_place
        else args.output or source.with_name(
            source.stem + "-heading" + source.suffix
        )
    )

    text = source.read_text(encoding="utf-8")
    result = convert(text)

    target.write_text(result, encoding="utf-8")

    print(f"Saved: {target}")


if __name__ == "__main__":
    main()