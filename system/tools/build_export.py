"""Offline single-file HTML export of the GrantPath package.

Converts every package Markdown document to HTML with the pinned ``markdown``
package, concatenates them into one self-contained ``.html`` file with a table
of contents, and rewrites every cross-document relative link and heading anchor
into an in-page ``#`` anchor that resolves within the single file. No network
access and no system dependency — open the bundle in any browser and print to
PDF from there.

    python3 tools/build_export.py [--output PATH]

Default output: ``system/dist/grantpath-package.bundle.html`` (a build
artifact, git-ignored). ``tests/test_export_bundle.py`` asserts that every
internal link and anchor in the bundle resolves.
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path

import markdown

ROOT = Path(__file__).resolve().parents[2]

# The whole document set, in guided reading order (deliberately light).
PACKAGE_DOCS = [
    "PITCH.md",
    "DEMO.md",
    "COMPETITORS.md",
    "PLAYBOOK.md",
    "MILESTONES.md",
    "README.md",
    "OPERATIONS.md",
    "LICENSE",
]

LINK_RE = re.compile(r"\[([^\]]*)\]\(([^)]+)\)")
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*$")


def doc_order():
    """Ordered, de-duplicated list of every package doc that exists on disk."""
    seen, ordered = set(), []
    for rel in PACKAGE_DOCS:
        if rel in seen or not (ROOT / rel).is_file():
            continue
        seen.add(rel)
        ordered.append(rel)
    return ordered


def doc_id(rel: str) -> str:
    """Stable in-page id namespace for a doc, e.g. competitors-md."""
    return re.sub(r"[^a-z0-9]+", "-", rel.lower()).strip("-")


def slugify(text: str) -> str:
    """GitHub-style heading slug (matches the anchors used in the docs)."""
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    s = text.strip().lower()
    s = re.sub(r"[^a-z0-9 _\-]", "", s)
    s = s.strip().replace(" ", "-")
    return s


def heading_anchor(did: str, slug: str, used: set) -> str:
    """Per-doc unique anchor id, replicating GitHub's -1/-2 suffixes."""
    base = f"{did}--{slug}" if slug else did
    anchor, n = base, 0
    while anchor in used:
        n += 1
        anchor = f"{base}-{n}"
    used.add(anchor)
    return anchor


def resolve_target(rel: str, target: str, doc_keys: set):
    """(doc_key, anchor_slug) for an internal link, or None if external."""
    target = target.strip()
    if target.startswith(("http://", "https://", "mailto:")):
        return None
    if target.startswith("#"):
        return rel, target[1:]
    path, _, frag = target.partition("#")
    if not path:
        return rel, frag
    base_dir = Path(rel).parent
    key = str((base_dir / path).as_posix())
    parts: list[str] = []
    for seg in key.split("/"):
        if seg == "..":
            if parts:
                parts.pop()
        elif seg not in ("", "."):
            parts.append(seg)
    key = "/".join(parts)
    if key in doc_keys:
        return key, frag
    return None


def render_doc(rel: str, doc_ids: dict, doc_keys: set) -> str:
    """One doc -> an HTML section with rewritten links and heading ids."""
    did = doc_ids[rel]
    text = (ROOT / rel).read_text(errors="replace")

    if not rel.endswith(".md"):
        return _section(did, "License",
                        f'<pre class="license">{_escape(text)}</pre>')

    used = set()
    out_lines = []
    title = rel
    for line in text.splitlines():
        hm = HEADING_RE.match(line)
        if hm:
            hashes, htext = hm.group(1), hm.group(2)
            anchor = heading_anchor(did, slugify(htext), used)
            if title == rel:
                title = re.sub(r"`", "", htext)
            out_lines.append(f"{hashes} {htext} {{: #{anchor} }}")
        else:
            out_lines.append(line)

    def _sub(m: re.Match) -> str:
        label, target = m.group(1), m.group(2)
        if target.strip().startswith(("http://", "https://", "mailto:")):
            return m.group(0)
        resolved = resolve_target(rel, target, doc_keys)
        if resolved is None:
            return label  # non-bundled file: keep the text, drop the link
        tgt_rel, frag = resolved
        tgt_did = doc_ids[tgt_rel]
        if frag:
            return f"[{label}](#{tgt_did}--{frag})"
        return f"[{label}](#doc--{tgt_did})"

    md_text = LINK_RE.sub(_sub, "\n".join(out_lines))
    html = markdown.markdown(
        md_text,
        extensions=["tables", "fenced_code", "sane_lists", "attr_list",
                    "md_in_html"],
    )
    return _section(did, title, html)


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _section(did: str, title: str, body: str) -> str:
    return f'<section id="doc--{did}" class="doc">\n{body}\n</section>'


def build() -> str:
    docs = doc_order()
    doc_keys = set(docs)
    doc_ids = {rel: doc_id(rel) for rel in docs}
    sections = [render_doc(rel, doc_ids, doc_keys) for rel in docs]
    toc_rows = [f'<li><a href="#doc--{doc_ids[rel]}">'
                f"{rel.rsplit('/', 1)[-1]}</a></li>" for rel in docs]
    toc = ('<nav class="toc"><h2>Contents</h2><ol>' + "".join(toc_rows)
           + "</ol></nav>")
    return _PAGE.format(toc=toc, body="\n".join(sections))


_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>GrantPath — Proposal Package</title>
<style>
 body {{ font-family: -apple-system, Segoe UI, Roboto, Helvetica, Arial, sans-serif;
   max-width: 46rem; margin: 0 auto; padding: 2rem 1.25rem; color: #1a1a1a;
   line-height: 1.55; }}
 h1, h2, h3, h4 {{ line-height: 1.25; }}
 table {{ border-collapse: collapse; width: 100%; margin: 1rem 0; font-size: 0.92em; }}
 th, td {{ border: 1px solid #ccc; padding: 0.4rem 0.55rem; text-align: left;
   vertical-align: top; }}
 code, pre {{ font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }}
 pre {{ background: #f6f6f6; padding: 0.75rem; overflow-x: auto; }}
 pre.license {{ white-space: pre-wrap; }}
 .toc {{ border: 1px solid #ddd; padding: 0.5rem 1rem 1rem; margin-bottom: 2rem;
   background: #fafafa; }}
 section.doc {{ border-top: 3px solid #e2e2e2; padding-top: 1.25rem;
   margin-top: 2.5rem; }}
 .byline {{ color: #6b7480; margin-top: -0.5rem; }}
 footer.byline {{ margin-top: 3rem; border-top: 1px solid #ddd;
   padding-top: 0.75rem; font-size: 0.9em; text-align: center; }}
 @media print {{ section.doc {{ page-break-before: always; }} }}
</style></head><body>
<h1>GrantPath — Proposal Package</h1>
<p class="byline">A Back Road Creative product</p>
{toc}
{body}
<footer class="byline">GrantPath — a Back Road Creative product</footer>
</body></html>"""


def main() -> None:
    ap = argparse.ArgumentParser(description="Build the offline HTML bundle.")
    ap.add_argument(
        "--output",
        default=str(ROOT / "system" / "dist" / "grantpath-package.bundle.html"))
    args = ap.parse_args()
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(build(), encoding="utf-8")
    print(f"Wrote {out} ({out.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()
