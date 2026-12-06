"""Regression tests for the browser-slot launch path.

The real-world failure: Chromium died without removing its profile singleton
files. The next launch saw the stale lock, refused to start, and the slot was
reported broken even though the port and code were unchanged.
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import browser_ports as bp


def _profile_with_lock(tmp_path: Path, pid: int) -> Path:
    profile = tmp_path / "profile"
    profile.mkdir()
    for name in ("SingletonLock", "SingletonCookie", "SingletonSocket",
                 "DevToolsActivePort"):
        (profile / name).symlink_to(f"parrot-{pid}")
    return profile


def test_dead_profile_lock_is_removed(tmp_path):
    profile = _profile_with_lock(tmp_path, 99999999)
    removed = bp._clean_stale_profile_locks(str(profile))
    assert "SingletonLock" in removed
    assert not (profile / "SingletonLock").exists()


def test_live_profile_lock_is_kept(tmp_path):
    profile = _profile_with_lock(tmp_path, os.getpid())
    removed = bp._clean_stale_profile_locks(str(profile))
    assert removed == []
    assert (profile / "SingletonLock").is_symlink()


def test_launch_env_never_carries_proxy(monkeypatch):
    # Chromium honors ambient proxy variables; the slot browser launch env
    # is an allowlist that must neutralize every proxy variable in any
    # ambient environment (scrapes stay direct in every proxy mode).
    monkeypatch.setenv("HTTP_PROXY", "http://10.0.0.1:3128")
    monkeypatch.setenv("https_proxy", "http://10.0.0.1:3128")
    monkeypatch.setenv("ALL_PROXY", "socks5://10.0.0.1:1080")
    env = bp._launch_env()
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy",
                "ALL_PROXY", "all_proxy"):
        assert env[key] == ""
    assert env["NO_PROXY"] == "*" and env["no_proxy"] == "*"
    monkeypatch.setenv("GREYSEARCH_SEARCH_PROXY", "on")
    assert bp._launch_env()["GREYSEARCH_SEARCH_PROXY"] == "on"
