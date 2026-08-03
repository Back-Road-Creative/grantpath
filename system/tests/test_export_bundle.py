"""Offline bundle: every package doc is included and every internal link
and anchor in the generated HTML resolves within the single file."""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import pytest

import build_export

HREF_RE = re.compile(r'href="#([^"]+)"')
ID_RE = re.compile(r'id="([^"]+)"')


@pytest.fixture(scope="module")
def html():
    """build() is pure — same docs on disk, same string — so the two tests
    below assert against one shared render instead of building it twice."""
    return build_export.build()


def test_all_package_docs_present():
    docs = build_export.doc_order()
    assert docs == build_export.PACKAGE_DOCS  # nothing missing on disk


def test_every_internal_link_resolves(html):
    ids = set(ID_RE.findall(html))
    hrefs = HREF_RE.findall(html)
    assert hrefs, "bundle has no internal links at all?"
    missing = [h for h in hrefs if h not in ids]
    assert missing == [], f"dangling anchors: {missing[:10]}"


def test_bundle_is_self_contained(html):
    # No external stylesheets, scripts, or images — one file, offline.
    assert "<script" not in html.lower()
    assert 'rel="stylesheet"' not in html
    assert "<img" not in html.lower()
    assert "GrantPath — Proposal Package" in html
