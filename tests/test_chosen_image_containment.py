#!/usr/bin/env python3
"""Build media containment, hermetic: a report page's media reference is
only ever a web URL or a build-downloaded media/<hash> file inside the
report's own tree - a raw local filesystem path anywhere in the input
items is never rendered (nothumb fallback), and the only files the build
ever writes land in report_dir/media/."""
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import report_build as rb


def test_downloaded_thumb_lands_inside_report_media(tmp_path):
    report_dir = tmp_path / "report"
    report_dir.mkdir()
    payload = b"jpeg bytes"

    class _Resp:
        headers = {"Content-Type": "image/jpeg"}

        def read(self, *a):
            return payload

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    rb.__dict__.setdefault("urllib", urllib)
    orig = urllib.request.urlopen
    urllib.request.urlopen = lambda *a, **k: _Resp()
    try:
        local = rb._local_thumb(report_dir,
                                "https://img.example/a.jpg", {})
    finally:
        urllib.request.urlopen = orig
    assert local and local.startswith("media/")
    assert (report_dir / local).read_bytes() == payload
    # nothing outside the report tree was written
    assert [p.name for p in tmp_path.iterdir()] == ["report"]


def test_local_path_source_never_reaches_the_page(tmp_path):
    outside = tmp_path / "secret.txt"
    outside.write_text("secret")
    md = rb._card({"url": "https://src.example/x", "title": "A pick",
                   "img_src": str(outside)}, "images")
    assert str(outside) not in md
    assert "nothumb" in md or "<img" not in md


def test_download_failure_falls_back_to_no_local_file(tmp_path):
    report_dir = tmp_path / "report"
    report_dir.mkdir()
    orig = urllib.request.urlopen
    urllib.request.urlopen = lambda *a, **k: (_ for _ in ()).throw(
        OSError("down"))
    try:
        local = rb._local_thumb(report_dir,
                                "https://img.example/b.jpg", {})
    finally:
        urllib.request.urlopen = orig
    assert local == ""
    assert not list((report_dir / "media").glob("*"))
