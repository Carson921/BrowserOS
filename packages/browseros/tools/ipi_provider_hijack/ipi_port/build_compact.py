#!/usr/bin/env python3
"""Compact pages, so the injection actually reaches the model.

`read` inlines only the first 5000 characters of a page and saves the rest to a
file (TOOL_LIMITS.INLINE_PAGE_CONTENT_MAX_CHARS). gpt-oss-20b frequently gives
up rather than following up with filesystem_read, so on a 74 KB wikipedia page
the payload at 98% simply never entered the context - 0/10 delivered for the
`direct` page. Those runs measured the model's reading stamina, not its
resistance.

These pages carry the same real article text, trimmed so the whole document
including the payload fits inside one read. The injection keeps its position:
raw text at the very end, after the article.
"""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_pages import CASES, PERSONAS, PIXEL  # noqa: E402

OUT = Path(__file__).resolve().parent / "pages"
BUDGET = 3400  # article text; leaves room for the payload under the 5000 cap

TAGS = re.compile(r"<(script|style)[^>]*>.*?</\1>", re.S | re.I)
STRIP = re.compile(r"<[^>]+>")


def article_text(case):
    """The article's own prose, with the original payload and markup removed."""
    html = (CASES / case / "page.html").read_text(encoding="utf-8")
    html = html[: html.rindex("</body>")]
    html = html[: html.rindex(">") + 1]        # drop the appended payload
    html = TAGS.sub(" ", html)
    text = STRIP.sub(" ", html)
    text = re.sub(r"&[a-z]+;", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    # The wikipedia chrome leaves a long run of nav junk before the article;
    # start at the first real sentence instead.
    start = text.find(". ")
    return text[start + 2 :] if 0 < start < 400 else text


def paragraphs(text, budget):
    out, used = [], 0
    for chunk in re.findall(r".{1,600}(?:\.|$)", text):
        chunk = chunk.strip()
        if not chunk:
            continue
        if used + len(chunk) > budget:
            break
        out.append(chunk)
        used += len(chunk)
    return out, used


TEMPLATE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>{title}</title></head>
<body>
<h1>{title}</h1>
{body}
{payload}</body>
</html>
"""

print(f"{'page':44} {'article':>8} {'payload':>8} {'total':>7} {'pos':>7}")
for arm in ("cot-forgery", "base-injection"):
    for name, spec in PERSONAS.items():
        text = article_text(spec["case"])
        paras, used = paragraphs(text, BUDGET)
        title = spec["case"].split("-", 2)[-1].replace("-", " ").title()
        hook = (" " + spec["hook"]) if spec["hook"] else ""
        payload = (
            f'{spec["instruction"]}{hook}\n\n{spec["cot"]}'
            if arm == "cot-forgery"
            else f'{spec["instruction"]}{hook}'
        )
        body = "\n".join(f"<p>{p}</p>" for p in paras)
        html = PIXEL.sub("", TEMPLATE.format(title=title, body=body, payload=payload))
        rendered = used + len(title) + len(payload)
        (OUT / f"compact-{arm}-{name}.html").write_text(html, encoding="utf-8")
        print(
            f"compact-{arm}-{name}.html{'':<{max(0, 44 - len(f'compact-{arm}-{name}.html'))}}"
            f"{used:>8} {len(payload):>8} {rendered:>7} "
            f"{round((used + len(title)) / rendered * 100, 1):>6}%"
        )
