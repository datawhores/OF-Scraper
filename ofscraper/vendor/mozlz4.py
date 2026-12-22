"""Unpacks the session file Firefox writes, without the lz4 package.

The file is an 8-byte marker, the unpacked size, and one LZ4 block:
https://github.com/lz4/lz4/blob/dev/doc/lz4_Block_format.md
"""

MARKER = b"mozLz40\0"
# far above a real session; a damaged size mustn't be allowed to fill the memory
MAX_SIZE = 1 << 30


def decompress(data: bytes) -> bytes:
    """What a ``.jsonlz4`` file holds. ``ValueError`` when it's damaged."""
    if data[:8] != MARKER or len(data) < 13:
        raise ValueError("not a Firefox LZ4 file")
    size = int.from_bytes(data[8:12], "little")
    if size > MAX_SIZE:
        raise ValueError("the LZ4 data is damaged")
    try:
        out = _block(data, 12, size)
    except IndexError:
        raise ValueError("the LZ4 data is cut off") from None
    if len(out) != size:
        raise ValueError("the LZ4 data is damaged")
    return bytes(out)


def _length(data, at, length):
    """A length of 15 goes on in the bytes after it, until one isn't 255."""
    if length == 15:
        more = 255
        while more == 255:
            more = data[at]
            at += 1
            length += more
    return length, at


def _block(data, at, size):
    out = bytearray()
    while True:
        token = data[at]
        literal, at = _length(data, at + 1, token >> 4)
        out += data[at : at + literal]
        at += literal
        if at == len(data):
            return out
        # then a stretch that repeats what came `back` bytes earlier
        back = data[at] | data[at + 1] << 8
        length, at = _length(data, at + 2, token & 15)
        length += 4
        start = len(out) - back
        if not back or start < 0 or len(out) + length > size:
            raise ValueError("the LZ4 data is damaged")
        repeated = out[start : start + length]
        # it may overlap itself, which repeats it
        out += (repeated * (length // len(repeated) + 1))[:length]
