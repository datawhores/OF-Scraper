"""Regression tests for bounded sensitive log redaction and regex caching."""

import ofscraper.__main__  # noqa: F401
import ofscraper.sites.fansly.live as fansly_live
import ofscraper.utils.logs.classes.classes as log_classes
import ofscraper.utils.logs.utils.sensitive as sensitive


def test_rotating_fansly_tokens_do_not_grow_user_added_patterns(monkeypatch):
    monkeypatch.setattr(sensitive, "_USER_ADDED_PATTERNS", {})
    monkeypatch.setattr(sensitive.paths, "get_username", lambda: None)

    for i in range(50):
        fansly_live.mask_url_secrets(
            f"https://live.example.invalid/m.m3u8?token=rotatingtoken_{i:04d}_secret"
            f"&vt=variant_{i:04d}_secret"
        )
    assert sensitive._USER_ADDED_PATTERNS == {}

    fmt = log_classes.SensitiveFormatter()
    out = fmt._filter(
        "url=https://live.example.invalid/m.m3u8?token=rotatingtoken_0049_secret"
        "&vt=variant_0049_secret"
    )
    assert "rotatingtoken_0049_secret" not in out
    assert "variant_0049_secret" not in out
    assert "https://live.example.invalid/m.m3u8" in out

    # Non-standard query param names are registered once by name, not per value
    for i in range(20):
        fansly_live.mask_url_secrets(
            f"https://live.example.invalid/m.m3u8?custom_auth=secretvalue_{i:04d}"
        )
    assert len(sensitive._USER_ADDED_PATTERNS) == 1
    out2 = fmt._filter(
        "https://live.example.invalid/m.m3u8?custom_auth=secretvalue_9999"
    )
    assert "secretvalue_9999" not in out2


def test_compile_pattern_caches_compiled_regexes():
    sensitive.compile_pattern.cache_clear()
    p1 = sensitive.compile_pattern(r"([?&])(token|vt)=[^&\"'\s]+")
    p2 = sensitive.compile_pattern(r"([?&])(token|vt)=[^&\"'\s]+")
    assert p1 is p2
    assert sensitive.compile_pattern.cache_info().hits >= 1
