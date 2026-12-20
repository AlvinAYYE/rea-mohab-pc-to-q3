"""UE 4.25 .uasset / .umap NameMap remapper and in-place property patcher.

Allows porting PC UE 4.25 level maps (.umap) to Quest 3 by remapping PC asset
paths (e.g., /Game/R6/...) to Quest 3 native Mobile/R6DM equivalents while
recomputing UE4 FName hashes and updating all FPackageFileSummary and ExportMap
offsets cleanly.
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path
from typing import Dict, List, Optional, Tuple


def _make_ue4_deprecated_crc_table() -> List[int]:
    tbl: List[int] = []
    for i in range(256):
        c = i << 24
        for _ in range(8):
            c = ((c << 1) ^ 0x04C11DB7) if (c & 0x80000000) else (c << 1)
            c &= 0xFFFFFFFF
        tbl.append(c)
    return tbl


_UE4_DEP_CRC_TABLE = _make_ue4_deprecated_crc_table()


def ue4_fname_hashes(s: str) -> Tuple[int, int]:
    """Compute UE 4.25 (NonCasePreservingHash, CasePreservingHash) uint16 pair."""
    # NonCasePreservingHash: FCrc::Strihash_DEPRECATED (1-byte uppercase ASCII)
    h = 0
    for ch in s.upper():
        c = ord(ch)
        h = ((h >> 8) & 0x00FFFFFF) ^ _UE4_DEP_CRC_TABLE[(h ^ (c & 0xFF)) & 0xFF]
        if c > 0xFF:
            h = ((h >> 8) & 0x00FFFFFF) ^ _UE4_DEP_CRC_TABLE[(h ^ ((c >> 8) & 0xFF)) & 0xFF]
    nci = h & 0xFFFF

    # CasePreservingHash: FCrc::StrCrc32 (each char as uint32 LE)
    b4 = b"".join(struct.pack("<I", ord(ch)) for ch in s)
    cp = zlib.crc32(b4) & 0xFFFF
    return nci, cp


def parse_summary_offsets(data: bytes) -> Dict[str, int]:
    """Parse FPackageFileSummary of a UE 4.25 .uasset/.umap and record field positions."""
    pos = 0
    tag, _lver, _lue3, _fver, _licver = struct.unpack_from("<Iiiii", data, pos)
    if tag != 0x9E2A83C1:
        raise ValueError(f"Invalid UE4 package tag: {hex(tag)}")
    pos += 20

    (cv_cnt,) = struct.unpack_from("<i", data, pos)
    pos += 4 + cv_cnt * 20

    fields: Dict[str, int] = {}
    fields["total_hdr_sz_pos"] = pos
    (fields["total_hdr_sz"],) = struct.unpack_from("<i", data, pos)
    pos += 4

    (slen,) = struct.unpack_from("<i", data, pos)
    pos += 4 + (slen if slen >= 0 else (-slen * 2))

    # PackageFlags(4), NameCount(4), NameOffset(4)
    pos += 4
    fields["name_cnt"], fields["name_off"] = struct.unpack_from("<ii", data, pos)
    pos += 8

    # GatherableTextDataCount(4), GatherableTextDataOffset(4)
    fields["gather_off_pos"] = pos + 4
    fields["gather_cnt"], fields["gather_off"] = struct.unpack_from("<ii", data, pos)
    pos += 8

    # ExportCount, ExportOffset, ImportCount, ImportOffset
    fields["exp_off_pos"] = pos + 4
    fields["imp_off_pos"] = pos + 12
    (
        fields["exp_cnt"],
        fields["exp_off"],
        fields["imp_cnt"],
        fields["imp_off"],
    ) = struct.unpack_from("<iiii", data, pos)
    pos += 16

    # DependsOffset, SoftPackageReferencesCount/Offset, SearchableNamesOffset, ThumbnailTableOffset
    fields["dep_off_pos"] = pos
    fields["soft_off_pos"] = pos + 8
    fields["search_off_pos"] = pos + 12
    fields["thumb_off_pos"] = pos + 16
    (
        fields["dep_off"],
        fields["soft_cnt"],
        fields["soft_off"],
        fields["search_off"],
        fields["thumb_off"],
    ) = struct.unpack_from("<iiiii", data, pos)
    pos += 20

    # Guid(16) + Generations
    pos += 16
    (gen_cnt,) = struct.unpack_from("<i", data, pos)
    pos += 4 + gen_cnt * 8

    # SavedByEngineVersion + CompatibleWithEngineVersion
    for _ in range(2):
        pos += 10
        (blen,) = struct.unpack_from("<i", data, pos)
        pos += 4 + (blen if blen >= 0 else (-blen * 2))

    # CompressionFlags + CompressedChunks
    pos += 4
    (cchunks_cnt,) = struct.unpack_from("<i", data, pos)
    pos += 4 + cchunks_cnt * 16

    # PackageSource(4) + AdditionalPackagesToCook
    pos += 4
    (add_cnt,) = struct.unpack_from("<i", data, pos)
    pos += 4
    for _ in range(add_cnt):
        (al,) = struct.unpack_from("<i", data, pos)
        pos += 4 + (al if al >= 0 else (-al * 2))

    # AssetRegistryDataOffset(i32), BulkDataStartOffset(i64), WorldTileInfoDataOffset(i32)
    fields["ar_off_pos"] = pos
    fields["bulk_off_pos"] = pos + 4
    fields["wt_off_pos"] = pos + 12
    fields["ar_off"], fields["bulk_off"], fields["wt_off"] = struct.unpack_from("<iqi", data, pos)
    pos += 16

    # ChunkIDs
    (cid_cnt,) = struct.unpack_from("<i", data, pos)
    pos += 4 + cid_cnt * 4

    # PreloadDependencyCount(i32), PreloadDependencyOffset(i32)
    fields["preload_off_pos"] = pos + 4
    fields["preload_cnt"], fields["preload_off"] = struct.unpack_from("<ii", data, pos)
    pos += 8

    fields["summary_end"] = pos
    if pos != fields["name_off"]:
        raise ValueError(f"Summary end {pos} != NameOffset {fields['name_off']}")
    return fields


def read_name_map(data: bytes, name_off: int, name_cnt: int) -> Tuple[List[Tuple[str, bool, int, int]], int]:
    """Read NameMap entries -> list of (text, is_utf16, nci, cp) and end_offset."""
    p = name_off
    entries: List[Tuple[str, bool, int, int]] = []
    for _ in range(name_cnt):
        (l,) = struct.unpack_from("<i", data, p)
        p += 4
        if l >= 0:
            raw = data[p : p + l]
            p += l
            s = raw.decode("utf-8", errors="replace").rstrip("\x00")
            is_u16 = False
        else:
            raw = data[p : p + (-l) * 2]
            p += (-l) * 2
            s = raw.decode("utf-16-le", errors="replace").rstrip("\x00")
            is_u16 = True
        nci, cp = struct.unpack_from("<HH", data, p)
        p += 4
        entries.append((s, is_u16, nci, cp))
    return entries, p


def remap_uasset_names(
    in_uasset: Path,
    out_uasset: Path,
    replacements: Dict[str, str],
) -> Tuple[int, List[str]]:
    """Remap exact NameMap strings in a UE 4.25 .uasset/.umap and adjust all offsets.

    Returns (changed_count, resulting_imported_game_packages).
    """
    data = in_uasset.read_bytes()
    f = parse_summary_offsets(data)
    entries, name_end = read_name_map(data, f["name_off"], f["name_cnt"])

    new_name_buf = bytearray()
    changed = 0
    new_names: List[str] = []
    for s, is_u16, nci, cp in entries:
        if s in replacements:
            ns = replacements[s]
            changed += 1
            nci, cp = ue4_fname_hashes(ns)
            is_u16 = False
        else:
            ns = s
        new_names.append(ns)
        if is_u16:
            raw = ns.encode("utf-16-le") + b"\x00\x00"
            new_name_buf += struct.pack("<i", -(len(raw) // 2))
            new_name_buf += raw
        else:
            raw = ns.encode("utf-8") + b"\x00"
            new_name_buf += struct.pack("<i", len(raw))
            new_name_buf += raw
        new_name_buf += struct.pack("<HH", nci, cp)

    old_name_len = name_end - f["name_off"]
    delta = len(new_name_buf) - old_name_len

    out = bytearray()
    out += data[: f["name_off"]]
    out += new_name_buf
    out += data[name_end:]

    if delta != 0:
        # Shift summary header size & all section offsets after NameMap
        struct.pack_into("<i", out, f["total_hdr_sz_pos"], f["total_hdr_sz"] + delta)

        for key in (
            "gather_off",
            "exp_off",
            "imp_off",
            "dep_off",
            "soft_off",
            "search_off",
            "thumb_off",
            "ar_off",
            "wt_off",
            "preload_off",
        ):
            val = f[key]
            if val > f["name_off"]:
                struct.pack_into("<i", out, f[f"{key}_pos"], val + delta)

        if f["bulk_off"] > f["name_off"]:
            struct.pack_into("<q", out, f["bulk_off_pos"], f["bulk_off"] + delta)

        # Shift every Export's SerialOffset in ExportMap (stride = (dep_off - exp_off) // exp_cnt)
        exp_cnt = f["exp_cnt"]
        if exp_cnt > 0:
            old_stride = (f["dep_off"] - f["exp_off"]) // exp_cnt
            new_exp_off = f["exp_off"] + delta
            for i in range(exp_cnt):
                eb = new_exp_off + i * old_stride
                serial_sz, serial_off = struct.unpack_from("<qq", out, eb + 28)
                struct.pack_into("<q", out, eb + 36, serial_off + delta)

    out_uasset.parent.mkdir(parents=True, exist_ok=True)
    out_uasset.write_bytes(bytes(out))

    # Self-verify the output package can be parsed cleanly and collect Game package imports
    out_bytes = bytes(out)
    vf = parse_summary_offsets(out_bytes)
    vnames, _ = read_name_map(out_bytes, vf["name_off"], vf["name_cnt"])
    vname_strs = [x[0] for x in vnames]
    pkgs: List[str] = []
    p = vf["imp_off"]
    for _ in range(vf["imp_cnt"]):
        _, _, cn_i, _, _, on_i, _ = struct.unpack_from("<iiiiiii", out_bytes, p)
        p += 28
        if vname_strs[cn_i] == "Package" and vname_strs[on_i].startswith("/Game/"):
            pkgs.append(vname_strs[on_i])
    return changed, sorted(set(pkgs))


def patch_uexp_scalar_props(
    uasset_path: Path,
    in_uexp: Path,
    out_uexp: Path,
    export_name: str,
    float_overrides: Optional[Dict[str, float]] = None,
    int_overrides: Optional[Dict[str, int]] = None,
) -> Dict[str, Tuple[float, float]]:
    """Patch FloatProperty / IntProperty values in-place inside a specific Export of .uexp."""
    float_overrides = float_overrides or {}
    int_overrides = int_overrides or {}

    hdr = uasset_path.read_bytes()
    f = parse_summary_offsets(hdr)
    entries, _ = read_name_map(hdr, f["name_off"], f["name_cnt"])
    names = [x[0] for x in entries]

    stride = (f["dep_off"] - f["exp_off"]) // f["exp_cnt"]
    target_span: Optional[Tuple[int, int]] = None
    for i in range(f["exp_cnt"]):
        eb = f["exp_off"] + i * stride
        _, _, _, _, on_i, on_n, _ = struct.unpack_from("<iiiiiiI", hdr, eb)
        serial_sz, serial_off = struct.unpack_from("<qq", hdr, eb + 28)
        on = names[on_i]
        if on_n > 0:
            on = f"{on}_{on_n - 1}"
        if on == export_name:
            target_span = (serial_off - f["total_hdr_sz"], serial_sz)
            break

    if target_span is None:
        raise ValueError(f"Export '{export_name}' not found in {uasset_path}")

    uexp = bytearray(in_uexp.read_bytes())
    base, span_sz = target_span
    pos = base
    end = base + span_sz
    patched: Dict[str, Tuple[float, float]] = {}

    while pos + 8 <= end:
        ni, _ = struct.unpack_from("<ii", uexp, pos)
        pos += 8
        if not (0 <= ni < len(names)):
            break
        pname = names[ni]
        if pname == "None":
            break
        ti, _ = struct.unpack_from("<ii", uexp, pos)
        pos += 8
        ptype = names[ti]
        sz, _arr_idx = struct.unpack_from("<ii", uexp, pos)
        pos += 8

        if ptype == "BoolProperty":
            pos += 1
            gf = uexp[pos]
            pos += 1 + (16 if gf else 0)
            continue
        elif ptype == "StructProperty":
            pos += 8 + 16
            gf = uexp[pos]
            pos += 1 + (16 if gf else 0)
            pos += sz
            continue
        elif ptype in ("ArrayProperty", "ByteProperty", "EnumProperty", "SetProperty"):
            pos += 8
            if ptype == "EnumProperty":
                pass
            gf = uexp[pos]
            pos += 1 + (16 if gf else 0)
            pos += sz
            continue
        elif ptype == "MapProperty":
            pos += 16
            gf = uexp[pos]
            pos += 1 + (16 if gf else 0)
            pos += sz
            continue
        else:
            gf = uexp[pos]
            pos += 1 + (16 if gf else 0)
            val_pos = pos
            pos += sz
            if ptype == "FloatProperty" and sz == 4 and pname in float_overrides:
                (old_val,) = struct.unpack_from("<f", uexp, val_pos)
                new_val = float(float_overrides[pname])
                struct.pack_into("<f", uexp, val_pos, new_val)
                patched[pname] = (old_val, new_val)
            elif ptype == "IntProperty" and sz == 4 and pname in int_overrides:
                (old_val,) = struct.unpack_from("<i", uexp, val_pos)
                new_val = int(int_overrides[pname])
                struct.pack_into("<i", uexp, val_pos, new_val)
                patched[pname] = (old_val, new_val)

    out_uexp.parent.mkdir(parents=True, exist_ok=True)
    out_uexp.write_bytes(bytes(uexp))
    return patched
