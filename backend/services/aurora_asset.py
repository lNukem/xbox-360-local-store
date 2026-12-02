"""Build Aurora .asset files (RXEA container + D3D9 texture headers).

Pixel data is stored uncompressed (k_8_8_8_8, linear, rows padded to 256
bytes) in A,R,G,B byte order. This mirrors what AuroraAsset.dll produces
with useCompression=0 and is understood by Aurora's renderer via the
fetch constants in the texture header.
"""

import struct

MAGIC = 0x52584541  # 'RXEA'
VERSION = 1

ASSET_ICON = 0
ASSET_BANNER = 1
ASSET_BOXART = 2
ASSET_SLOT = 3
ASSET_BACKGROUND = 4
ASSET_SCREENSHOT_START = 5
ASSET_SCREENSHOT_END = 24
ENTRY_COUNT = 25

# Fetch constants for uncompressed k_8_8_8_8 (format 6), endian 8in32 (2),
# swizzle ZYXW (R<->B swap so stored A,R,G,B shows correctly), dimension 2D.
_FC1_UNCOMPRESSED = 0x86
_FC3_SWIZZLE_ZYXW = 0x0C14
_FC4 = 0x00000000
_FC5_DIM_2D = 0x00000A00


def _pack_texture(img):
    """PIL RGBA image -> (52-byte texture header, video data bytes)."""
    if img.mode != "RGBA":
        img = img.convert("RGBA")
    w, h = img.size
    r, g, b, a = img.split()
    from PIL import Image as _Image
    argb = _Image.merge("RGBA", (a, r, g, b)).tobytes()

    row_bytes = w * 4
    pitch_bytes = (row_bytes + 255) & ~255
    vid = bytearray(pitch_bytes * h)
    for y in range(h):
        src = argb[y * row_bytes:(y + 1) * row_bytes]
        vid[y * pitch_bytes:y * pitch_bytes + row_bytes] = src

    pitch_field = pitch_bytes // 128  # pitch in pixels >> 5 (px = bytes/4)
    fc0 = (pitch_field << 22) | 2  # type=2 (texture), tiled=0
    fc2 = (w - 1) | ((h - 1) << 13)
    header = struct.pack(
        ">13I",
        0x00000003,  # Common
        0x00000001,  # RefCount
        0x00000000,  # Fence
        0x00000000,  # ReadFence
        0x00000000,  # Identifier
        0xFFFF0000,  # BaseFlush
        0xFFFF0000,  # MipFlush
        fc0,
        _FC1_UNCOMPRESSED,
        fc2,
        _FC3_SWIZZLE_ZYXW,
        _FC4,
        _FC5_DIM_2D,
    )
    return header, bytes(vid)


def build_asset(textures):
    """textures: {entry_index: (header, vid)} -> complete .asset file bytes."""
    flags = 0
    sscount = 0
    dsize = 0
    offset = 0
    entries = []
    for i in range(ENTRY_COUNT):
        if i in textures:
            header, vid = textures[i]
            if len(header) != 52:
                raise ValueError("texture header must be 52 bytes")
            entries.append((offset, len(vid), header))
            flags |= 1 << i
            if ASSET_SCREENSHOT_START <= i <= ASSET_SCREENSHOT_END:
                sscount += 1
            offset += len(vid)
            dsize += len(vid)
        else:
            entries.append((0, 0, b"\x00" * 52))

    out = bytearray()
    out += struct.pack(">III", MAGIC, VERSION, dsize)
    out += struct.pack(">II", flags, sscount)
    for off, size, header in entries:
        out += struct.pack(">III", off, size, 0)
        out += header
    if len(out) > 2048:
        raise ValueError("entry table overflow")
    out += b"\x00" * (2048 - len(out))
    for i in sorted(textures):
        out += textures[i][1]
    return bytes(out)


def build_entry(img):
    """PIL image -> (header, vid) ready for build_asset."""
    return _pack_texture(img)


def cover_fit(img, size, blur_fill=False):
    """Resize img to exactly `size` (w, h), cropping overflow (cover)."""
    from PIL import Image
    tw, th = size
    sw, sh = img.size
    scale = max(tw / sw, th / sh)
    nw, nh = max(tw, round(sw * scale)), max(th, round(sh * scale))
    img = img.resize((nw, nh), Image.LANCZOS)
    left = (nw - tw) // 2
    top = (nh - th) // 2
    return img.crop((left, top, left + tw, top + th))


def contain_fit(img, size, bg=(0, 0, 0, 0)):
    """Resize img to fit inside `size`, centered on a transparent canvas."""
    from PIL import Image
    tw, th = size
    sw, sh = img.size
    scale = min(tw / sw, th / sh)
    nw, nh = max(1, round(sw * scale)), max(1, round(sh * scale))
    img = img.resize((nw, nh), Image.LANCZOS)
    canvas = Image.new("RGBA", (tw, th), bg)
    canvas.paste(img, ((tw - nw) // 2, (th - nh) // 2), img)
    return canvas


def compose_boxart(front, background=None, back=None, spine=None, size=(900, 600)):
    """Wraparound box texture: задник слева, корешок, front cover справа.

    Совпадает с раскладкой обложек XboxUnity (front занимает правые ~47%
    текстуры 900x600). back (если есть) включает корешок и занимает всю
    левую зону; без него слева остаётся размытый фон, а корешок рисуется
    тёмной полосой (или картинкой spine, если передана).
    """
    from PIL import Image, ImageFilter
    tw, th = size
    front_w = round(tw * 0.47)
    spine_w = round(tw * 0.03)
    spine_x = tw - front_w - spine_w
    if back is not None:
        # back уже содержит корешок — покрывает задник и корешок целиком
        canvas = Image.new("RGBA", size, (24, 24, 24, 255))
        canvas.paste(cover_fit(back.convert("RGBA"), (tw - front_w, th)), (0, 0))
    elif background is not None:
        canvas = cover_fit(background.convert("RGBA"), size)
        canvas = canvas.filter(ImageFilter.GaussianBlur(6))
        dark = Image.new("RGBA", size, (0, 0, 0, 110))
        canvas = Image.alpha_composite(canvas, dark)
    else:
        canvas = Image.new("RGBA", size, (24, 24, 24, 255))
    # корешок рисуем отдельно, только если его нет в составе back
    if back is None:
        if spine is not None:
            spine_img = cover_fit(spine.convert("RGBA"), (spine_w, th))
        else:
            spine_img = Image.new("RGBA", (spine_w, th), (10, 10, 10, 255))
        canvas.paste(spine_img, (spine_x, 0))
    # front cover, flush right, full height; никогда не залезает
    # на зону задника/корешка (максимум front_w, шов ровный)
    fw, fh = front.size
    scale = th / fh
    front_r = front.convert("RGBA").resize((round(fw * scale), th), Image.LANCZOS)
    if front_r.width > front_w:
        front_r = front_r.crop((front_r.width - front_w, 0, front_r.width, th))
    canvas.paste(front_r, (tw - front_r.width, 0), front_r)
    return canvas
