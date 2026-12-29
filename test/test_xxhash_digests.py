"""Stored hashes must not change with the xxhash version (#404 step 4):
medias.hash in existing databases and profile IDs were made with these."""

import pytest
import xxhash

from ofscraper.utils.hash import _calc_hash

DATA = b"ofscraper media hash pin"


def test_xxh128_digest_is_unchanged():
    assert xxhash.xxh128(DATA).hexdigest() == "26437130c38a29f102af0efd3cf07be7"
    assert xxhash.xxh128().hexdigest() == "99aa06d3014798d86001c324468d497f"


def test_xxh32_digest_is_unchanged():
    assert xxhash.xxh32(DATA).hexdigest() == "e9384262"


def test_media_file_hash_is_unchanged(tmp_path):
    path = tmp_path / "media.mp4"
    path.write_bytes(DATA * 10_000)  # several read blocks
    assert _calc_hash(path) == "e8aa41d1ac9a7efaa1bbdce860769acc"


def test_profile_ids_are_unchanged():
    """Profile media IDs are xxh128 of the URL; xxhash 3 encoded strings as
    UTF-8, and xxhash 4 needs bytes, so the IDs must stay the same."""
    url = "https://public.onlyfans.com/files/a/b/avatar.jpg"
    assert xxhash.xxh128(url.encode("utf-8")).hexdigest() == (
        "4ad2069aff6afcff9d5e3b3072bdcd95"
    )


def test_file_hash_uses_the_default_block_size_when_none_is_set(tmp_path):
    from ofscraper.utils.digest import file_hash

    path = tmp_path / "media.mp4"
    path.write_bytes(DATA * 10_000)
    expected = xxhash.xxh128(DATA * 10_000).hexdigest()
    assert file_hash(path, None) == file_hash(path, 0) == expected


@pytest.mark.slow
def test_digest_module_imports_without_settings():
    import subprocess
    import sys

    code = (
        "import sys, ofscraper.utils.digest;"
        "sys.exit('ofscraper.utils.settings' in sys.modules)"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr[-2000:]
