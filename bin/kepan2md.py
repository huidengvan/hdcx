#!/usr/bin/env python3

# 直接修改原文件
# python /home/zuokun/git-repos/hdcx/bin/kepan2md.py /home/zuokun/git-repos/hdcx/refs/xmfw/s4/s4-zsxs12-qxbwl-yzszs.md -i

# 递归批量处理当前目录及所有子目录
# find . -type f -iname '*.md' \
#     -exec python3 kepan2md.py {} -i \;

import argparse
import re
from pathlib import Path

STEMS = '甲乙丙丁戊己庚辛壬癸'
PATTERN = re.compile(
    r'^[ \t]*(?:#{1,6}[ \t]+)?'
    r'(?P<title>(?P<stem>[甲乙丙丁戊己庚辛壬癸])'
    r'[零〇一二三四五六七八九十百千万两]+.*)$'
)


def convert(text):
    lines = text.splitlines(keepends=True)
    matches = []
    fence = None
    frontmatter = bool(lines and lines[0].strip() == '---')
    for i, line in enumerate(lines):
        if frontmatter:
            if i > 0 and line.strip() in ('---', '...'):
                frontmatter = False
            continue
        body = line.rstrip('\r\n')
        marker = re.match(r'^ {0,3}(`{3,}|~{3,})(.*)$', body)
        if fence:
            if marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence) and not marker[2].strip():
                fence = None
            continue
        if marker:
            fence = marker[1]
            continue
        match = PATTERN.match(body)
        if match:
            matches.append((i, match, line[len(body):]))
    if not matches:
        return text
    base = min(STEMS.index(m['stem']) for _, m, _ in matches)
    for i, m, ending in matches:
        level = min(2 + STEMS.index(m['stem']) - base, 6)
        lines[i] = '#' * level + ' ' + m['title'] + ending
    return ''.join(lines)


def main():
    parser = argparse.ArgumentParser(description='Convert kepan to dynamic Markdown headings')
    parser.add_argument('input', type=Path)
    group = parser.add_mutually_exclusive_group()
    group.add_argument('-o', '--output', type=Path)
    group.add_argument('-i', '--in-place', action='store_true')
    args = parser.parse_args()
    source = args.input
    target = source if args.in_place else args.output or source.with_name(source.stem + '-heading' + source.suffix)
    with source.open(encoding='utf-8', newline='') as f:
        text = f.read()
    result = convert(text)
    if target != source or result != text:
        with target.open('w', encoding='utf-8', newline='') as f:
            f.write(result)
    print(f'{"Converted" if result != text else "Unchanged"}: {target}')


if __name__ == '__main__':
    main()
