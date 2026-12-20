"""UE 4.25 PC (DXT1/DXT5/BC5/BC7/G8/BGRA8) -> Quest 3 Android Vulkan (ASTC) Texture2D transcoder.

Uses:
- `texture2ddecoder` for BC1/BC3/BC5/BC7 decoding
- `Pillow` for optional max-res cap (default 2048x2048) & high-quality Lanczos mipmap generation
- Official ARM `astcenc-avx2.exe` (`work/bin/astcenc-avx2.exe`) for fast hardware-grade ASTC encoding
  - Color / Mask textures -> PF_ASTC_6x6 (sRGB or Linear)
  - Normal maps (PF_BC5 / TC_Normalmap) -> PF_ASTC_4x4 (Linear, reconstructed Z)
  - Single-channel PF_G8 -> kept as PF_G8 (natively supported on Android Vulkan) or downscaled to max_res
"""

from __future__ import annotations

import math
import os
import struct
import subprocess
import tempfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import texture2ddecoder
from PIL import Image

try:
    from tools.uasset_remap import parse_summary_offsets, read_name_map, remap_uasset_names
except ImportError:
    from uasset_remap import parse_summary_offsets, read_name_map, remap_uasset_names

ROOT = Path(__file__).resolve().parent.parent
ASTCENC = ROOT / "work" / "bin" / "astcenc-avx2.exe"

# FByteBulkData flags (UE 4.25)
BULKDATA_PAYLOAD_AT_EOF = 0x0001
BULKDATA_FORCE_INLINE = 0x0040  # Actually Quest uses 0x48 (SingleUse|ForceInlinePayload)
BULKDATA_INLINE_FLAGS = 0x0048
BULKDATA_UBULK_FLAGS = 0x0501  # PayloadAtEndOfFile | Force_NOT_InlinePayload | PayloadInSeperateFile


def _decode_pc_mip(raw: bytes, w: int, h: int, pf: str) -> Image.Image:
    if w <= 0 or h <= 0 or w > 16384 or h > 16384:
        raise ValueError(f"Invalid mip dimensions: {w}x{h}")
    bx = (w + 3) // 4
    by = (h + 3) // 4
    if pf == "PF_DXT1":
        need = bx * by * 8
        if len(raw) < need:
            raise ValueError(f"Truncated BC1 data: {len(raw)} < {need} for {w}x{h}")
        bgra = texture2ddecoder.decode_bc1(raw, w, h)
        return Image.frombytes("RGBA", (w, h), bgra, "raw", "BGRA")
    if pf == "PF_DXT5":
        need = bx * by * 16
        if len(raw) < need:
            raise ValueError(f"Truncated BC3 data: {len(raw)} < {need} for {w}x{h}")
        bgra = texture2ddecoder.decode_bc3(raw, w, h)
        return Image.frombytes("RGBA", (w, h), bgra, "raw", "BGRA")
    if pf == "PF_BC7":
        need = bx * by * 16
        if len(raw) < need:
            raise ValueError(f"Truncated BC7 data: {len(raw)} < {need} for {w}x{h}")
        bgra = texture2ddecoder.decode_bc7(raw, w, h)
        return Image.frombytes("RGBA", (w, h), bgra, "raw", "BGRA")
    if pf == "PF_BC5":
        need = bx * by * 16
        if len(raw) < need:
            raise ValueError(f"Truncated BC5 data: {len(raw)} < {need} for {w}x{h}")
        bgra = texture2ddecoder.decode_bc5(raw, w, h)
        img = Image.frombytes("RGBA", (w, h), bgra, "raw", "BGRA")
        # BC5 decodes X->R, Y->G, B=0; reconstruct unit normal Z->B for clean ASTC normal encoding
        px = img.tobytes()
        out = bytearray(len(px))
        for i in range(0, len(px), 4):
            r = px[i]
            g = px[i + 1]
            nx = (r / 127.5) - 1.0
            ny = (g / 127.5) - 1.0
            nz_sq = 1.0 - nx * nx - ny * ny
            nz = math.sqrt(nz_sq) if nz_sq > 0.0 else 0.0
            b = max(0, min(255, int(round((nz * 0.5 + 0.5) * 255.0))))
            out[i] = r
            out[i + 1] = g
            out[i + 2] = b
            out[i + 3] = 255
        return Image.frombytes("RGBA", (w, h), bytes(out))
    if pf == "PF_B8G8R8A8":
        need = w * h * 4
        if len(raw) < need:
            raise ValueError(f"Truncated BGRA8 data: {len(raw)} < {need} for {w}x{h}")
        return Image.frombytes("RGBA", (w, h), raw[:need], "raw", "BGRA")
    if pf == "PF_G8":
        need = w * h
        if len(raw) < need:
            raise ValueError(f"Truncated G8 data: {len(raw)} < {need} for {w}x{h}")
        return Image.frombytes("L", (w, h), raw[:need])
    raise NotImplementedError(f"Unsupported PC PixelFormat: {pf}")


def _encode_astc_mip(img: Image.Image, block: str, srgb: bool, tmp_dir: Path, idx: int) -> bytes:
    png_path = tmp_dir / f"mip_{idx}.png"
    astc_path = tmp_dir / f"mip_{idx}.astc"
    img.convert("RGBA").save(png_path)
    mode = "-cs" if srgb else "-cl"
    cmd = [
        str(ASTCENC),
        mode,
        str(png_path),
        str(astc_path),
        block,
        "-fast",
        "-silent",
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    astc_data = astc_path.read_bytes()
    # Strip 16-byte .astc file header (magic 13 AB A1 5C + blockdim + x/y/z dims)
    if astc_data[:4] != b"\x13\xab\xa1\x5c":
        raise RuntimeError(f"Unexpected ASTC header: {astc_data[:4].hex()}")
    return astc_data[16:]


def _is_srgb_texture(names: List[str], uexp: bytes, pf_offset: int, asset_name: str) -> bool:
    # Check if SRGB BoolProperty is set to False in Texture2D properties before platform data
    low = asset_name.lower()
    if any(k in low for k in ("_nml", "_normal", "_rgh", "_rough", "_mtl", "_metal", "_mask", "_ao", "_orm", "_mrs", "_pak1")) or low.endswith("_n"):
        return False
    if "TC_Normalmap" in names or "TC_Masks" in names or "TC_Grayscale" in names:
        return False
    # Inspect serialized BoolProperty SRGB in header properties (uexp[:pf_offset])
    if "SRGB" in names:
        srgb_idx = names.index("SRGB")
        pat = struct.pack("<ii", srgb_idx, 0)
        p = uexp.find(pat, 0, pf_offset)
        if p >= 0 and p + 25 <= pf_offset:
            # After name(8) + BoolProperty(8) + size(4=0) + arrIdx(4=0) -> bool byte at p+24
            if uexp[p + 24] == 0:
                return False
    return True


def parse_pc_texture_mip0(
    uasset: bytes,
    uexp: bytes,
    ubulk: Optional[bytes],
) -> Tuple[str, int, int, bytes, int, int, int, List[str]]:
    """Parse PC Texture2D and return (pf, w, h, mip0_raw, fname_pf_pos, plat_start, plat_end, names)."""
    f = parse_summary_offsets(uasset)
    names = [x[0] for x in read_name_map(uasset, f["name_off"], f["name_cnt"])[0]]
    pfs = [n for n in names if n.startswith("PF_")]
    if not pfs:
        raise ValueError("No PF_* PixelFormat found in NameMap")
    pf = pfs[0]
    pf_idx = names.index(pf)

    # Locate ASCII PF_ string inside FTexturePlatformData in .uexp
    asc = pf.encode("ascii") + b"\x00"
    apos = uexp.find(asc)
    if apos < 36:
        raise ValueError(f"ASCII {pf} not found in .uexp")

    # Layout right before ASCII PF string:
    # [fname_pf_pos]: FName(pf) (8B)
    # [+8]:  SkipOffset (8B i64)
    # [+16]: SizeX (4B i32)
    # [+20]: SizeY (4B i32)
    # [+24]: PackedData (4B u32)
    # [+28]: FString len (4B i32)
    # [+32]: ASCII PF string + \0
    plat_start = apos - 32
    fn_i, fn_n = struct.unpack_from("<ii", uexp, plat_start)
    if fn_i != pf_idx:
        raise ValueError(f"Expected FName index {pf_idx} at {plat_start}, got {fn_i}")

    sx, sy, packed = struct.unpack_from("<iiI", uexp, plat_start + 16)
    num_slices = packed & 0x3FFFFFFF
    if num_slices != 1 or "TextureCube" in names or "VolumeTexture" in names:
        raise ValueError(f"Non-2D texture skipped (slices={num_slices})")
    p = apos + len(asc)
    first_mip, num_mips = struct.unpack_from("<ii", uexp, p)
    p += 8

    mip0_raw: Optional[bytes] = None
    mip0_w = mip0_h = 0

    for m in range(num_mips):
        (_b_cooked,) = struct.unpack_from("<i", uexp, p)
        p += 4
        flags, _elem_cnt, bulk_sz, bulk_off = struct.unpack_from("<iiiq", uexp, p)
        p += 20
        inline_pos = p
        if (flags & 0x100) == 0 and (flags & 0x001) == 0 and bulk_sz > 0:
            p += bulk_sz
        mx, my, _mz = struct.unpack_from("<iii", uexp, p)
        p += 12

        if m == 0:
            mip0_w, mip0_h = mx, my
            if flags & 0x100:
                if ubulk is None:
                    raise ValueError("Mip0 stored in .ubulk but no .ubulk provided")
                # bulk_off = ubulk_offset - (total_hdr_sz + len(uexp) - 4)
                ub_off = bulk_off + (f["total_hdr_sz"] + len(uexp) - 4)
                mip0_raw = ubulk[ub_off : ub_off + bulk_sz]
            else:
                mip0_raw = uexp[inline_pos : inline_pos + bulk_sz]

    if mip0_raw is None:
        raise ValueError("Texture has 0 mips")

    # End of platform data (before trailing 4-byte 0 + FName("None") + PACKAGE_FILE_TAG)
    plat_end = p
    return pf, mip0_w, mip0_h, mip0_raw, plat_start, plat_end, f["total_hdr_sz"], names


def transcode_pc_texture_to_quest_astc(
    uasset: bytes,
    uexp: bytes,
    ubulk: Optional[bytes],
    src_gp: str,
    dst_gp: str,
    max_res: int = 2048,
) -> Tuple[bytes, bytes, Optional[bytes], str, Tuple[int, int]]:
    """Transcode a PC UE 4.25 Texture2D into a Quest 3 ASTC (or G8) Texture2D."""
    pf, w, h, mip0_raw, plat_start, plat_end, _old_hdr_sz, names = parse_pc_texture_mip0(uasset, uexp, ubulk)
    asset_name = src_gp.rsplit("/", 1)[-1]
    is_normal = (pf == "PF_BC5") or ("TC_Normalmap" in names)
    is_srgb = _is_srgb_texture(names, uexp, plat_start, asset_name)

    img0 = _decode_pc_mip(mip0_raw, w, h, pf)
    # Downscale only if larger than max_res (keep aspect ratio, power of two)
    if max(w, h) > max_res:
        scale = max_res / float(max(w, h))
        nw = max(4, int(round(w * scale)))
        nh = max(4, int(round(h * scale)))
        img0 = img0.resize((nw, nh), Image.Resampling.LANCZOS)
        w, h = nw, nh

    # Choose target Quest format
    if pf == "PF_G8":
        target_pf = "PF_G8"
        astc_block = None
    elif is_normal:
        target_pf = "PF_ASTC_4x4"
        astc_block = "4x4"
    else:
        target_pf = "PF_ASTC_6x6"
        astc_block = "6x6"

    # Build mip chain from (w, h) down to (1, 1)
    mips_imgs: List[Tuple[int, int, Image.Image]] = []
    cw, ch = w, h
    cur_img = img0
    while True:
        mips_imgs.append((cw, ch, cur_img))
        if cw == 1 and ch == 1:
            break
        nw, nh = max(1, cw // 2), max(1, ch // 2)
        cur_img = cur_img.resize((nw, nh), Image.Resampling.LANCZOS)
        cw, ch = nw, nh

    # Encode each mip
    encoded_mips: List[Tuple[int, int, bytes]] = []
    if astc_block is None:
        for mw, mh, mimg in mips_imgs:
            encoded_mips.append((mw, mh, mimg.convert("L").tobytes()))
    else:
        with tempfile.TemporaryDirectory(prefix="astc_") as td:
            td_path = Path(td)
            for idx, (mw, mh, mimg) in enumerate(mips_imgs):
                data = _encode_astc_mip(mimg, astc_block, is_srgb, td_path, idx)
                encoded_mips.append((mw, mh, data))

    # Step 1: Remap NameMap in .uasset (pf -> target_pf, src_gp -> dst_gp)
    repl: Dict[str, str] = {}
    if pf != target_pf:
        repl[pf] = target_pf
    if dst_gp != src_gp:
        repl[src_gp] = dst_gp

    if repl:
        with tempfile.TemporaryDirectory(prefix="ua_") as td:
            in_p = Path(td) / "in.uasset"
            out_p = Path(td) / "out.uasset"
            in_p.write_bytes(uasset)
            remap_uasset_names(in_p, out_p, repl)
            new_ua = bytearray(out_p.read_bytes())
    else:
        new_ua = bytearray(uasset)

    nf = parse_summary_offsets(bytes(new_ua))
    new_hdr_sz = nf["total_hdr_sz"]
    new_names = [x[0] for x in read_name_map(bytes(new_ua), nf["name_off"], nf["name_cnt"])[0]]
    target_pf_idx = new_names.index(target_pf)

    # Split mips: >=128px go to .ubulk (streamed), <=64px inline inside .uexp (matches Quest stock layout)
    # First compute exact uexp size so we know ubulk base offset = -(new_hdr_sz + new_uexp_len - 4)
    prefix = uexp[:plat_start]
    suffix = uexp[plat_end:]  # starts with 0x00000000 + FName("None") + PACKAGE_FILE_TAG

    pf_ascii = target_pf.encode("ascii") + b"\x00"
    plat_hdr_len = 8 + 8 + 4 + 4 + 4 + 4 + len(pf_ascii) + 4 + 4

    ubulk_buf = bytearray()
    # Pre-calculate uexp mip section length
    mips_uexp_len = 0
    for mw, mh, mdata in encoded_mips:
        is_ubulk = max(mw, mh) >= 128
        # cooked(4) + flags(4) + elem_cnt(4) + bulk_sz(4) + bulk_off(8) + [inline] + mx(4)+my(4)+mz(4)
        mips_uexp_len += 4 + 20 + (0 if is_ubulk else len(mdata)) + 12

    new_uexp_len = len(prefix) + plat_hdr_len + mips_uexp_len + len(suffix)
    new_skip_offset = new_hdr_sz + len(prefix) + plat_hdr_len + mips_uexp_len

    # Build new .uexp and .ubulk
    out_uexp = bytearray()
    out_uexp += prefix
    # FTexturePlatformData header
    out_uexp += struct.pack("<ii", target_pf_idx, 0)
    out_uexp += struct.pack("<q", new_skip_offset)
    out_uexp += struct.pack("<iiI", w, h, 1)  # PackedData = NumSlices(1)
    out_uexp += struct.pack("<i", len(pf_ascii)) + pf_ascii
    out_uexp += struct.pack("<ii", 0, len(encoded_mips))  # FirstMipToSerialize=0 (keep full 2K!)

    for mw, mh, mdata in encoded_mips:
        is_ubulk = max(mw, mh) >= 128
        out_uexp += struct.pack("<i", 1)  # bCooked = 1
        if is_ubulk:
            ub_pos = len(ubulk_buf)
            ubulk_buf += mdata
            bulk_off = ub_pos - (new_hdr_sz + new_uexp_len - 4)
            out_uexp += struct.pack("<iiiq", BULKDATA_UBULK_FLAGS, len(mdata), len(mdata), bulk_off)
        else:
            inline_data_uexp_pos = len(out_uexp) + 20
            bulk_off = new_hdr_sz + inline_data_uexp_pos
            out_uexp += struct.pack("<iiiq", BULKDATA_INLINE_FLAGS, len(mdata), len(mdata), bulk_off)
            out_uexp += mdata
        out_uexp += struct.pack("<iii", mw, mh, 1)

    out_uexp += suffix
    assert len(out_uexp) == new_uexp_len, f"uexp size mismatch: {len(out_uexp)} != {new_uexp_len}"

    # Update BulkDataStartOffset and Export[0].SerialSize in new_ua!
    # BulkDataStartOffset = new_hdr_sz + new_uexp_len - 4 (right before trailing 4-byte PACKAGE_FILE_TAG)
    struct.pack_into("<q", new_ua, nf["bulk_off_pos"], new_hdr_sz + new_uexp_len - 4)
    # Export[0] is the UTexture2D export: SerialSize = new_uexp_len - 4
    struct.pack_into("<q", new_ua, nf["exp_off"] + 28, new_uexp_len - 4)

    return bytes(new_ua), bytes(out_uexp), (bytes(ubulk_buf) if len(ubulk_buf) > 0 else None), target_pf, (w, h)
