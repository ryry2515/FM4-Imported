"""Decode Xbox 360 .xds car textures (DXT1/3/5, tiled) to PNG, for checking atlases."""
import io
import struct
import sys
import zipfile

import numpy as np
from PIL import Image

import fh6_to_fh1 as f6
from fh1_port_textures import xds_info

DXT = {18: ("DXT1", 8), 51: ("DXT1", 8), 19: ("DXT3", 16), 52: ("DXT3", 16), 20: ("DXT5", 16), 53: ("DXT5", 16)}


def decode(data: bytes) -> Image.Image:
    info = xds_info(data)
    f = struct.unpack_from(">6I", data, 28)
    tiled = f[0] >> 31
    w, h = info["w"], info["h"]
    four, bb = DXT[info["fmt"]]
    bw, bh = (w + 3) // 4, (h + 3) // 4
    aw, ah = (bw + 31) & ~31, (bh + 31) & ~31
    raw = np.frombuffer(data, np.uint8, offset=52)
    raw = raw[: len(raw) // 2 * 2].reshape(-1, 2)[:, ::-1].reshape(-1)          # 8in16 swap
    yy, xx = np.mgrid[0:bh, 0:bw].astype(np.int64)
    off = f6.xg_address_2d_tiled_offset(xx.ravel(), yy.ravel(), aw, bb) if tiled else (yy * bw + xx).ravel()
    blocks = raw[: (off.max() + 1) * bb].reshape(-1, bb)[off]
    dds = bytearray(128)
    struct.pack_into("<4sIIIIIII", dds, 0, b"DDS ", 124, 0x1007, h, w, 0, 0, 1)
    struct.pack_into("<II4s", dds, 76, 32, 4, four.encode())
    struct.pack_into("<I", dds, 108, 0x1000)
    return Image.open(io.BytesIO(bytes(dds) + blocks.tobytes())).convert("RGBA")


if __name__ == "__main__":
    z = zipfile.ZipFile(sys.argv[1])
    for n in sys.argv[3:]:
        img = decode(z.read(n))
        out = f"{sys.argv[2]}/{n.split('/')[-1]}.png"
        img.save(out)
        print(out, img.size)
