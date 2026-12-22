"""File digests shared by downloads and offline library tools."""

import io

DEFAULT_BLOCK_SIZE = io.DEFAULT_BUFFER_SIZE * 128


def file_hash(path, block_size=None):
    """Hash the current contents, even if another file used this path earlier.

    A missing or zero block size uses the default, so a large video is never
    read into memory at once.
    """
    import xxhash

    size = block_size or DEFAULT_BLOCK_SIZE
    digest = xxhash.xxh128()
    with open(path, "rb") as source:
        for block in iter(lambda: source.read(size), b""):
            digest.update(block)
    return digest.hexdigest()
