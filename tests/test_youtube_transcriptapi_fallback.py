"""Fork-local TranscriptAPI (transcriptapi.com) fallback for YouTube transcripts.

Migrated from the standalone ``skills/last30days/scripts/test_ta_fallback.py``,
which sat outside ``testpaths = ["tests"]`` and so never ran in the suite.
"""

import threading
import time

import pytest

from lib import captions, env, youtube_yt


@pytest.fixture(autouse=True)
def _unresolved_ta_key(monkeypatch):
    """Start every test with an unresolved key; monkeypatch restores the globals."""
    monkeypatch.setattr(youtube_yt, "_TA_KEY_RESOLVED", False)
    monkeypatch.setattr(youtube_yt, "_TA_KEY_CACHE", "")


def _patch_get_config(monkeypatch, fake):
    # _ta_key() imports get_config lazily from .env, so patching the env module
    # attribute is what the function actually sees.
    monkeypatch.setattr(env, "get_config", fake)


def test_ta_key_comes_from_get_config_and_is_cached(monkeypatch):
    calls = {"n": 0}

    def fake_get_config(policy=None):
        calls["n"] += 1
        return {"TRANSCRIPT_API_KEY": " sk_test "}

    _patch_get_config(monkeypatch, fake_get_config)

    assert youtube_yt._ta_key() == "sk_test"
    assert youtube_yt._ta_key() == "sk_test"
    assert calls["n"] == 1


def test_ta_key_resolves_once_under_concurrent_first_use(monkeypatch):
    """Parallel transcript workers reach _ta_key() together on the first video."""
    calls = {"n": 0}
    lock = threading.Lock()

    def slow_get_config(policy=None):
        with lock:
            calls["n"] += 1
        time.sleep(0.05)  # widen the race window between the check and the write
        return {"TRANSCRIPT_API_KEY": "sk_test"}

    _patch_get_config(monkeypatch, slow_get_config)

    results = []
    threads = [
        threading.Thread(target=lambda: results.append(youtube_yt._ta_key()))
        for _ in range(5)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert results == ["sk_test"] * 5
    assert calls["n"] == 1, "get_config ran once per worker instead of once per process"


def _patch_ta_http(monkeypatch, response):
    seen = {}

    def fake_get(url, **kwargs):
        seen["url"] = url
        seen["kwargs"] = kwargs
        return response

    monkeypatch.setattr(youtube_yt, "_ta_key", lambda: "sk_test")
    monkeypatch.setattr(youtube_yt.http, "get", fake_get)
    return seen


def test_ta_fetch_transcript_cleans_and_caps_english(monkeypatch):
    seen = _patch_ta_http(
        monkeypatch,
        {"transcript": "  hello   world\nhello\n" + "word " * 5000 + "end"},
    )

    out = youtube_yt._ta_fetch_transcript("dQw4w9WgXcQ")

    assert youtube_yt.TRANSCRIPTAPI_BASE in seen["url"]
    assert seen["kwargs"]["headers"]["Authorization"] == "Bearer sk_test"
    assert "User-Agent" in seen["kwargs"]["headers"]
    assert out is not None
    assert len(out.split()) <= youtube_yt.TRANSCRIPT_MAX_WORDS
    assert "hello world" in out  # VTT-ish whitespace collapsed


def test_ta_fetch_transcript_caps_unspaced_cjk(monkeypatch):
    """A CJK transcript has no whitespace, so a split()-based cap never fires."""
    raw = "中文" * 7000
    _patch_ta_http(monkeypatch, {"transcript": raw})

    out = youtube_yt._ta_fetch_transcript("dQw4w9WgXcQ")

    expected = captions.limit_words(raw, youtube_yt.TRANSCRIPT_MAX_WORDS)
    assert out == expected
    assert len(out) < len(raw)
    assert out.endswith("...")


def test_ta_fetch_transcript_error_returns_none(monkeypatch):
    def boom(url, **kwargs):
        raise RuntimeError("403 Cloudflare")

    monkeypatch.setattr(youtube_yt, "_ta_key", lambda: "sk_test")
    monkeypatch.setattr(youtube_yt.http, "get", boom)

    assert youtube_yt._ta_fetch_transcript("abc") is None


@pytest.mark.parametrize("response", ["not a dict", {"transcript": "   "}, {"transcript": 7}])
def test_ta_fetch_transcript_rejects_unusable_payloads(monkeypatch, response):
    _patch_ta_http(monkeypatch, response)

    assert youtube_yt._ta_fetch_transcript("dQw4w9WgXcQ") is None


def _patch_keyless_cascade(monkeypatch, direct):
    monkeypatch.setattr(youtube_yt, "_ta_key", lambda: "sk_test")
    monkeypatch.setattr(youtube_yt, "is_ytdlp_installed", lambda: False)
    monkeypatch.setattr(youtube_yt, "_fetch_transcript_direct", direct)


def test_fetch_transcript_uses_ta_fallback_when_keyless_cascade_fails(monkeypatch):
    _patch_keyless_cascade(monkeypatch, lambda vid, status=None, timeout=30: None)
    monkeypatch.setattr(youtube_yt, "_ta_fetch_transcript", lambda vid: "server-side transcript")

    assert youtube_yt.fetch_transcript("xyz", "/tmp", status={}) == "server-side transcript"


def test_fetch_transcript_skips_ta_when_captions_proven_disabled(monkeypatch):
    def direct_no_captions(vid, status=None, timeout=30):
        if status is not None:
            status["no_caption_tracks"] = True
        return None

    _patch_keyless_cascade(monkeypatch, direct_no_captions)
    called = {"ta": False}

    def ta_fetch(vid):
        called["ta"] = True
        return "x"

    monkeypatch.setattr(youtube_yt, "_ta_fetch_transcript", ta_fetch)

    assert youtube_yt.fetch_transcript("xyz", "/tmp", status={}) is None
    assert not called["ta"]  # no credit spent on a proven caption-less video


def test_fetch_transcript_skips_ta_without_a_key(monkeypatch):
    monkeypatch.setattr(youtube_yt, "_ta_key", lambda: "")
    monkeypatch.setattr(youtube_yt, "is_ytdlp_installed", lambda: False)
    monkeypatch.setattr(youtube_yt, "_fetch_transcript_direct", lambda vid, status=None, timeout=30: None)
    called = {"ta": False}

    def ta_fetch(vid):
        called["ta"] = True
        return "x"

    monkeypatch.setattr(youtube_yt, "_ta_fetch_transcript", ta_fetch)

    assert youtube_yt.fetch_transcript("xyz", "/tmp", status={}) is None
    assert not called["ta"]
