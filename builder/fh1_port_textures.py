"""Solid-colour Xbox 360 .xds textures that reuse an existing header (same size/format/mips)."""

import struct


def xds_info(data: bytes) -> dict:
    f = struct.unpack_from(">6I", data, 28)
    return {"fmt": f[1] & 0x3F, "endian": (f[1] >> 6) & 3,
            "w": (f[2] & 0x1FFF) + 1, "h": ((f[2] >> 13) & 0x1FFF) + 1}


def solid_xds(template: bytes, kind: str = "white") -> bytes:
    """kind: 'white', 'black', 'normal' (flat normal map) or 'clear' (white, alpha 0).
    Uniform data, so tiling is irrelevant."""
    info = xds_info(template)
    fmt = info["fmt"]
    c565 = {"white": 0xFFFF, "black": 0x0000, "normal": 0x841F, "clear": 0xFFFF}[kind]
    color = struct.pack("<HHI", c565, c565, 0)
    a = 0x80 if kind == "normal" else 0x00 if kind == "clear" else 0xFF
    alpha = bytes([a, a]) + b"\x00" * 6
    if fmt in (18, 51):
        block = color
    elif fmt in (20, 53):
        block = alpha + color
    elif fmt in (19, 52):
        block = b"\xFF" * 8 + color
    elif fmt == 49:
        v = 0x80 if kind == "normal" else 0xFF
        block = (bytes([v, v]) + b"\x00" * 6) * 2
    elif fmt in (58, 59):
        v = 0x00 if kind == "black" else 0xFF
        block = bytes([v, v]) + b"\x00" * 6
    elif fmt in (6, 50):
        block = {"white": b"\xFF\xFF\xFF\xFF", "black": b"\xFF\x00\x00\x00", "normal": b"\xFF\x80\x80\xFF"}[kind]
    else:
        raise ValueError(f"unsupported texture format {fmt}")
    if info["endian"] == 1:
        block = bytes(b for i in range(0, len(block), 2) for b in (block[i + 1], block[i]))
    elif info["endian"] == 2:
        block = b"".join(block[i:i + 4][::-1] for i in range(0, len(block), 4))
    n = len(template) - 52
    return template[:52] + (block * (n // len(block) + 1))[:n]
