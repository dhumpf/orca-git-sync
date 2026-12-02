"""Changelog section (stdin) to plain sentences (stdout) for Orca Cloud, which shows Markdown raw."""

import re
import sys


def inline(text):
    text = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\1 (\2)", text)
    return text.replace("**", "").replace("`", "").strip()


def sentence(text):
    text = inline(text)
    if text and text[-1] not in ".!?":
        text += "."
    return text


def convert(md):
    out = []
    for line in md.splitlines():
        line = line.strip()
        if not line or re.fullmatch(r"\|?[\s|:-]*\|?", line):
            continue
        if line.startswith("|"):
            cells = [c.strip() for c in line.strip("|").split("|")]
            label, rest = cells[0], [c for c in cells[1:] if c]
            if not rest:
                continue
            body = " ".join(sentence(c) for c in rest)
            out.append(f"{inline(label)}: {body}" if label else body)
        elif line.startswith("#"):
            out.append(inline(line.lstrip("#")))
        elif re.match(r"[*-] ", line):
            s = sentence(line[2:])
            out.append(s[:1].upper() + s[1:])
        else:
            out.append(sentence(line))
    return "\n\n".join(out) + "\n" if out else ""


def main():
    text = convert(sys.stdin.read())
    if not text.strip():
        sys.exit("empty changelog section")
    if "|" in text:
        sys.exit("a pipe is left after the conversion, Orca Cloud would show it raw")
    sys.stdout.write(text)


if __name__ == "__main__":
    main()
