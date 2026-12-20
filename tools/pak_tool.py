"""UE4 Pak v9 reader/extractor with direct STORE-mode OBB (.zip) support.

Supports both:
- Raw UE4 .pak files (e.g., PC WindowsNoEditor paks)
- Uncompressed (STORE) Android .obb ZIP archives containing .pak files
  without extracting the multi-gigabyte .pak to disk.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import struct
import sys
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Dict, Iterable, List, Optional, Tuple

PAK_MAGIC = 0x5A6F12E1


class SubFileReader:
    """File-like view over a slice [base_offset, base_offset + size) of a BinaryIO."""

    def __init__(self, f: BinaryIO, base_offset: int, size: int):
        self._f = f
        self._base = base_offset
        self._size = size
        self._pos = 0

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        if whence == io.SEEK_SET:
            new_pos = offset
        elif whence == io.SEEK_CUR:
            new_pos = self._pos + offset
        elif whence == io.SEEK_END:
            new_pos = self._size + offset
        else:
            raise ValueError(f"Unsupported whence: {whence}")
        if new_pos < 0:
            raise ValueError(f"Negative seek position: {new_pos}")
        self._pos = new_pos
        return self._pos

    def tell(self) -> int:
        return self._pos

    def read(self, n: int = -1) -> bytes:
        remaining = max(0, self._size - self._pos)
        if n < 0 or n > remaining:
            n = remaining
        if n == 0:
            return b""
        self._f.seek(self._base + self._pos)
        data = self._f.read(n)
        self._pos += len(data)
        return data


@dataclass
class PakBlock:
    start: int
    end: int


@dataclass
class PakEntry:
    path: str
    offset: int
    compressed_size: int
    uncompressed_size: int
    compression_method: int
    flags: int
    compression_block_size: int
    blocks: List[PakBlock]


def _read_fstring(buf: bytes, pos: int) -> Tuple[str, int]:
    (length,) = struct.unpack_from("<i", buf, pos)
    pos += 4
    if length == 0:
        return "", pos
    if length < 0:
        char_count = -length
        raw = buf[pos : pos + char_count * 2]
        pos += char_count * 2
        return raw.decode("utf-16-le", errors="replace").rstrip("\x00"), pos
    raw = buf[pos : pos + length]
    pos += length
    return raw.decode("utf-8", errors="replace").rstrip("\x00"), pos


class PakReader:
    """Reads UE4 Pak v8/v9/v10/v11 (specifically tested on UE 4.25 Pak v9)."""

    def __init__(self, stream: BinaryIO, name: str = ""):
        self.stream = stream
        self.name = name
        self.version: int = 0
        self.index_offset: int = 0
        self.index_size: int = 0
        self.encrypted_index: bool = False
        self.compression_methods: List[str] = ["None"]
        self.mount_point: str = ""
        self.entries: Dict[str, PakEntry] = {}
        self._parse_footer_and_index()

    def _parse_footer_and_index(self) -> None:
        self.stream.seek(0, io.SEEK_END)
        file_size = self.stream.tell()
        tail_len = min(file_size, 512)
        self.stream.seek(file_size - tail_len)
        tail = self.stream.read(tail_len)

        magic_bytes = struct.pack("<I", PAK_MAGIC)
        idx = tail.rfind(magic_bytes)
        if idx < 0:
            raise ValueError(f"UE4 Pak magic not found in {self.name}")

        footer_size_from_magic = tail_len - idx
        # Pak v8/v9 layout before magic:
        # [EncryptionKeyGuid: 16 bytes][bEncryptedIndex: 1 byte] right before magic
        if idx >= 17:
            self.encrypted_index = tail[idx - 1] != 0
        else:
            self.encrypted_index = False

        if self.encrypted_index:
            raise ValueError(f"Pak index is encrypted in {self.name}")

        pos = idx + 4
        (self.version, self.index_offset, self.index_size) = struct.unpack_from(
            "<IQQ", tail, pos
        )
        pos += 20
        # IndexHash (20 bytes SHA-1)
        pos += 20
        # Version 9 adds bFrozenIndex (1 byte) BEFORE compression methods?
        # Wait: let's check both v8B (4x32=128) and v9 (1 byte frozen + 5x32=160 or 4x32=128)
        # In UE 4.25 Pak v9:
        # Footer from magic: 4(magic)+4(ver)+8(off)+8(size)+20(sha)+1(frozen)+5*32(160) = 205 bytes!
        self.compression_methods = ["None"]
        self.frozen_index = False
        if self.version == 9 and footer_size_from_magic == 205:
            self.frozen_index = tail[pos] != 0
            pos += 1
            for _ in range(5):
                raw_m = tail[pos : pos + 32].split(b"\x00", 1)[0].decode("ascii", errors="ignore")
                pos += 32
                if raw_m:
                    self.compression_methods.append(raw_m)
        elif self.version >= 8:
            # Generic scan of 32-byte compression method slots
            rem = tail[pos:]
            slot_start = 1 if (len(rem) % 32 == 1) else 0
            if slot_start == 1:
                self.frozen_index = rem[0] != 0
            for off in range(slot_start, len(rem) - 31, 32):
                raw_m = rem[off : off + 32].split(b"\x00", 1)[0].decode("ascii", errors="ignore")
                if raw_m:
                    self.compression_methods.append(raw_m)

        # Read index
        self.stream.seek(self.index_offset)
        index_buf = self.stream.read(self.index_size)
        if self.frozen_index:
            self._parse_frozen_index(index_buf)
        else:
            self._parse_index(index_buf)

    @staticmethod
    def _deref_frozen_ptr(buf: bytes, field_off: int) -> Optional[int]:
        (val,) = struct.unpack_from("<q", buf, field_off)
        if val == 0:
            return None
        if (val & 1) == 0:
            raise ValueError(f"Expected frozen pointer bit at 0x{field_off:x}, got 0x{val:x}")
        return field_off + (val >> 1)

    @classmethod
    def _read_frozen_string(cls, buf: bytes, field_off: int) -> str:
        ptr = cls._deref_frozen_ptr(buf, field_off)
        num, _max = struct.unpack_from("<ii", buf, field_off + 8)
        if ptr is None or num <= 0:
            return ""
        raw = buf[ptr : ptr + num * 2]
        return raw.decode("utf-16-le", errors="replace").rstrip("\x00")

    def _parse_frozen_index(self, buf: bytes) -> None:
        # FPakFrozenIndex layout (UE 4.25):
        # 0x00: FMemoryImageString MountPoint (16B)
        # 0x10: TMemoryImageArray<FPakEntry> Entries (16B)
        # 0x20: TMemoryImageMap<FMemoryImageString, FPakDirectory> Directories (56B)
        self.mount_point = self._read_frozen_string(buf, 0x00)

        entries_ptr = self._deref_frozen_ptr(buf, 0x10)
        entries_num, _ = struct.unpack_from("<ii", buf, 0x18)
        parsed_entries: List[PakEntry] = []
        if entries_ptr is not None:
            for i in range(entries_num):
                eb = entries_ptr + i * 0x50
                offset, comp_size, uncomp_size = struct.unpack_from("<QQQ", buf, eb)
                blk_ptr = self._deref_frozen_ptr(buf, eb + 0x30)
                blk_num, _ = struct.unpack_from("<ii", buf, eb + 0x38)
                blocks: List[PakBlock] = []
                if blk_ptr is not None and blk_num > 0:
                    for j in range(blk_num):
                        b_start, b_end = struct.unpack_from("<QQ", buf, blk_ptr + j * 16)
                        blocks.append(PakBlock(b_start, b_end))
                comp_block_size, comp_method = struct.unpack_from("<II", buf, eb + 0x40)
                flags = buf[eb + 0x48]
                parsed_entries.append(
                    PakEntry(
                        path="",
                        offset=offset,
                        compressed_size=comp_size,
                        uncompressed_size=uncomp_size,
                        compression_method=comp_method,
                        flags=flags,
                        compression_block_size=comp_block_size,
                        blocks=blocks,
                    )
                )

        dirs_ptr = self._deref_frozen_ptr(buf, 0x20)
        dirs_num, _ = struct.unpack_from("<ii", buf, 0x28)
        if dirs_ptr is None:
            return

        for di in range(dirs_num):
            db = dirs_ptr + di * 0x50
            dir_name = self._read_frozen_string(buf, db)
            files_ptr = self._deref_frozen_ptr(buf, db + 0x10)
            files_num, _ = struct.unpack_from("<ii", buf, db + 0x18)
            if files_ptr is None:
                continue
            for fi in range(files_num):
                fb = files_ptr + fi * 0x20
                file_name = self._read_frozen_string(buf, fb)
                (entry_idx,) = struct.unpack_from("<i", buf, fb + 0x10)
                if 0 <= entry_idx < len(parsed_entries):
                    full_path = f"{dir_name}{file_name}"
                    e = parsed_entries[entry_idx]
                    self.entries[full_path] = PakEntry(
                        path=full_path,
                        offset=e.offset,
                        compressed_size=e.compressed_size,
                        uncompressed_size=e.uncompressed_size,
                        compression_method=e.compression_method,
                        flags=e.flags,
                        compression_block_size=e.compression_block_size,
                        blocks=e.blocks,
                    )

    def _parse_index(self, buf: bytes) -> None:
        pos = 0
        self.mount_point, pos = _read_fstring(buf, pos)
        (entry_count,) = struct.unpack_from("<i", buf, pos)
        pos += 4

        for _ in range(entry_count):
            filename, pos = _read_fstring(buf, pos)
            entry, pos = self._read_entry(buf, pos, filename)
            self.entries[filename] = entry

    def _read_entry(self, buf: bytes, pos: int, filename: str) -> Tuple[PakEntry, int]:
        offset, comp_size, uncomp_size = struct.unpack_from("<QQQ", buf, pos)
        pos += 24
        if self.version >= 8:
            (comp_method,) = struct.unpack_from("<I", buf, pos)
            pos += 4
        else:
            (comp_method,) = struct.unpack_from("<I", buf, pos)
            pos += 4
        # SHA-1 hash (20 bytes)
        pos += 20

        blocks: List[PakBlock] = []
        if comp_method != 0:
            (block_count,) = struct.unpack_from("<I", buf, pos)
            pos += 4
            for _ in range(block_count):
                b_start, b_end = struct.unpack_from("<QQ", buf, pos)
                pos += 16
                blocks.append(PakBlock(b_start, b_end))

        flags = buf[pos]
        pos += 1
        (comp_block_size,) = struct.unpack_from("<I", buf, pos)
        pos += 4

        return (
            PakEntry(
                path=filename,
                offset=offset,
                compressed_size=comp_size,
                uncompressed_size=uncomp_size,
                compression_method=comp_method,
                flags=flags,
                compression_block_size=comp_block_size,
                blocks=blocks,
            ),
            pos,
        )

    def _entry_header_size(self, entry: PakEntry) -> int:
        # Serialized FPakEntry right before data at entry.offset:
        # offset(8) + comp_size(8) + uncomp_size(8) + comp_method(4) + hash(20) = 48
        # + if comp_method != 0: block_count(4) + block_count*16
        # + flags(1) + comp_block_size(4)
        sz = 48 + 5
        if entry.compression_method != 0:
            sz += 4 + len(entry.blocks) * 16
        return sz

    def read_file(self, path: str) -> bytes:
        entry = self.entries[path]
        if entry.flags & 0x01:
            raise ValueError(f"Entry is encrypted: {path}")

        if entry.compression_method == 0:
            hdr_sz = self._entry_header_size(entry)
            self.stream.seek(entry.offset + hdr_sz)
            return self.stream.read(entry.uncompressed_size)

        method_name = (
            self.compression_methods[entry.compression_method]
            if entry.compression_method < len(self.compression_methods)
            else f"Unknown({entry.compression_method})"
        )
        if method_name.lower() != "zlib":
            raise NotImplementedError(f"Unsupported compression method: {method_name}")

        out = bytearray()
        for blk in entry.blocks:
            # In Pak v5+, block offsets are relative to entry.offset
            blk_off = entry.offset + blk.start
            blk_len = blk.end - blk.start
            self.stream.seek(blk_off)
            comp_data = self.stream.read(blk_len)
            out.extend(zlib.decompress(comp_data))
        return bytes(out[: entry.uncompressed_size])


def open_pak_sources(path: Path) -> List[Tuple[str, BinaryIO, BinaryIO]]:
    """Return list of (label, pak_stream, underlying_file_handle_to_close)."""
    suffix = path.suffix.lower()
    if suffix == ".pak":
        f = open(path, "rb")
        return [(path.name, f, f)]
    if suffix == ".obb" or suffix == ".zip":
        results = []
        with zipfile.ZipFile(path, "r") as zf:
            infos = [zi for zi in zf.infolist() if zi.filename.lower().endswith(".pak")]
        for zi in infos:
            if zi.compress_type != zipfile.ZIP_STORED:
                raise ValueError(f"Compressed pak inside OBB not supported directly: {zi.filename}")
            f = open(path, "rb")
            # Calculate exact local file data offset from Local File Header
            f.seek(zi.header_offset)
            lfh = f.read(30)
            sig, _, _, _, _, _, _, _, _, name_len, extra_len = struct.unpack("<IHHHHHIIIHH", lfh)
            if sig != 0x04034B50:
                f.close()
                raise ValueError(f"Invalid ZIP local header in {path} for {zi.filename}")
            data_offset = zi.header_offset + 30 + name_len + extra_len
            sub = SubFileReader(f, data_offset, zi.file_size)
            results.append((f"{path.name}::{zi.filename}", sub, f))
        return results
    raise ValueError(f"Unsupported file type: {path}")


def iter_input_paths(target: Path) -> List[Path]:
    if target.is_file():
        return [target]
    paths: List[Path] = []
    for ext in ("*.pak", "*.obb"):
        paths.extend(sorted(target.glob(ext)))
    return paths


def cmd_list(args: argparse.Namespace) -> None:
    pattern = re.compile(args.grep, re.IGNORECASE) if args.grep else None
    total_matches = 0
    for p in iter_input_paths(Path(args.input)):
        for label, stream, handle in open_pak_sources(p):
            try:
                pak = PakReader(stream, label)
                matches = [
                    (k, v)
                    for k, v in pak.entries.items()
                    if (pattern is None or pattern.search(k))
                ]
                if matches or not args.only_matching_paks:
                    print(
                        f"=== {label} (v{pak.version}, mount='{pak.mount_point}', "
                        f"entries={len(pak.entries)}, matched={len(matches)}) ==="
                    )
                for k, v in matches[: args.limit if args.limit else None]:
                    print(f"  {v.uncompressed_size:12d}  {k}")
                total_matches += len(matches)
            finally:
                handle.close()
    print(f"Total matched entries: {total_matches}")


def cmd_extract(args: argparse.Namespace) -> None:
    pattern = re.compile(args.grep, re.IGNORECASE) if args.grep else None
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    extracted = 0
    for p in iter_input_paths(Path(args.input)):
        for label, stream, handle in open_pak_sources(p):
            try:
                pak = PakReader(stream, label)
                for k, v in pak.entries.items():
                    if pattern and not pattern.search(k):
                        continue
                    rel = k.lstrip("/").replace("..", "__")
                    dest = out_dir / rel
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    data = pak.read_file(k)
                    dest.write_bytes(data)
                    extracted += 1
                    if args.verbose:
                        print(f"[OK] {label} -> {rel} ({len(data)} bytes)")
            finally:
                handle.close()
    print(f"Extracted {extracted} files to {out_dir}")


def cmd_index(args: argparse.Namespace) -> None:
    """Dump a compact JSON manifest of all pak entries in a file or directory."""
    manifest = {}
    for p in iter_input_paths(Path(args.input)):
        for label, stream, handle in open_pak_sources(p):
            try:
                pak = PakReader(stream, label)
                manifest[label] = {
                    "version": pak.version,
                    "mount_point": pak.mount_point,
                    "compression_methods": pak.compression_methods,
                    "entry_count": len(pak.entries),
                    "entries": {
                        k: {
                            "size": v.uncompressed_size,
                            "comp_size": v.compressed_size,
                            "method": v.compression_method,
                        }
                        for k, v in pak.entries.items()
                    },
                }
            finally:
                handle.close()
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"Wrote manifest ({len(manifest)} paks) to {out_path}")


def _write_fstring(s: str) -> bytes:
    if not s:
        return struct.pack("<i", 0)
    raw = s.encode("utf-8") + b"\x00"
    return struct.pack("<i", len(raw)) + raw


def _serialize_pak_entry(
    offset: int,
    comp_size: int,
    uncomp_size: int,
    comp_method: int,
    sha1_digest: bytes,
    blocks: List[Tuple[int, int]],
    flags: int,
    comp_block_size: int,
) -> bytes:
    out = bytearray()
    out += struct.pack("<QQQI", offset, comp_size, uncomp_size, comp_method)
    out += sha1_digest
    if comp_method != 0:
        out += struct.pack("<I", len(blocks))
        for b_start, b_end in blocks:
            out += struct.pack("<QQ", b_start, b_end)
    out += struct.pack("<BI", flags, comp_block_size)
    return bytes(out)


def write_pak_v9(
    src_dir: Path,
    out_pak: Path,
    mount_point: str = "../../../",
    compress: bool = False,
    block_size: int = 65536,
) -> int:
    """Write a standard UE 4.25 Pak v9 (bFrozenIndex=0) file from src_dir."""
    files = sorted(p for p in src_dir.rglob("*") if p.is_file())
    if not files:
        raise ValueError(f"No files found in {src_dir}")

    out_pak.parent.mkdir(parents=True, exist_ok=True)
    index_records: List[Tuple[str, bytes]] = []
    used_zlib = False

    with open(out_pak, "wb") as f:
        for file_path in files:
            rel_path = file_path.relative_to(src_dir).as_posix()
            raw = file_path.read_bytes()
            uncomp_size = len(raw)
            entry_offset = f.tell()

            if compress and uncomp_size > 256:
                comp_method = 1
                used_zlib = True
                comp_chunks: List[bytes] = []
                for pos in range(0, uncomp_size, block_size):
                    comp_chunks.append(zlib.compress(raw[pos : pos + block_size]))
                payload = b"".join(comp_chunks)
                comp_size = len(payload)
                # Header size: 48 + 4 + num_blocks*16 + 5
                hdr_sz = 48 + 4 + len(comp_chunks) * 16 + 5
                blocks: List[Tuple[int, int]] = []
                cur = hdr_sz
                for ch in comp_chunks:
                    blocks.append((cur, cur + len(ch)))
                    cur += len(ch)
                c_blk_sz = block_size
            else:
                comp_method = 0
                payload = raw
                comp_size = uncomp_size
                blocks = []
                c_blk_sz = 0

            sha1_digest = hashlib.sha1(payload).digest()
            inline_hdr = _serialize_pak_entry(
                0, comp_size, uncomp_size, comp_method, sha1_digest, blocks, 0, c_blk_sz
            )
            index_hdr = _serialize_pak_entry(
                entry_offset,
                comp_size,
                uncomp_size,
                comp_method,
                sha1_digest,
                blocks,
                0,
                c_blk_sz,
            )
            f.write(inline_hdr)
            f.write(payload)
            index_records.append((rel_path, index_hdr))

        index_offset = f.tell()
        index_buf = bytearray()
        index_buf += _write_fstring(mount_point)
        index_buf += struct.pack("<i", len(index_records))
        for rel_path, index_hdr in index_records:
            index_buf += _write_fstring(rel_path)
            index_buf += index_hdr

        index_bytes = bytes(index_buf)
        index_size = len(index_bytes)
        index_hash = hashlib.sha1(index_bytes).digest()
        f.write(index_bytes)

        # Footer (222 bytes):
        # 16B EncryptionKeyGuid + 1B bEncryptedIndex + 4B Magic + 4B Version
        # + 8B IndexOffset + 8B IndexSize + 20B IndexHash + 1B bFrozenIndex + 5*32B CompressionMethods
        footer = bytearray()
        footer += b"\x00" * 16
        footer += struct.pack("<B", 0)
        footer += struct.pack("<IIQQ", PAK_MAGIC, 9, index_offset, index_size)
        footer += index_hash
        footer += struct.pack("<B", 0)  # bFrozenIndex = 0
        methods = ["Zlib"] if used_zlib else []
        for i in range(5):
            name = methods[i].encode("ascii") if i < len(methods) else b""
            footer += name.ljust(32, b"\x00")[:32]
        f.write(footer)

    return len(index_records)


def cmd_pack(args: argparse.Namespace) -> None:
    src_dir = Path(args.src)
    out_pak = Path(args.out)
    count = write_pak_v9(
        src_dir=src_dir,
        out_pak=out_pak,
        mount_point=args.mount,
        compress=args.compress,
    )
    print(f"Packed {count} files -> {out_pak} ({out_pak.stat().st_size} bytes, mount='{args.mount}')")

    # Self-verify using PakReader
    with open(out_pak, "rb") as f:
        r = PakReader(f, out_pak.name)
        assert len(r.entries) == count, f"Entry count mismatch: {len(r.entries)} != {count}"
    print(f"Verified readable by PakReader ({len(r.entries)} entries).")

    if args.obb:
        obb_path = Path(args.obb)
        obb_path.parent.mkdir(parents=True, exist_ok=True)
        inner_name = f"Mohab/Content/Paks/{out_pak.name}"
        with zipfile.ZipFile(obb_path, "w", compression=zipfile.ZIP_STORED) as zf:
            zf.write(out_pak, arcname=inner_name)
        print(f"Wrapped STORE OBB -> {obb_path} (inner: {inner_name}, {obb_path.stat().st_size} bytes)")


def main() -> None:
    ap = argparse.ArgumentParser(description="UE4 Pak v9 / Quest OBB inspector & extractor")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_list = sub.add_parser("list", help="List/search entries in .pak or .obb")
    p_list.add_argument("input", help="File or directory containing .pak / .obb")
    p_list.add_argument("--grep", help="Regex filter on entry path")
    p_list.add_argument("--limit", type=int, default=0, help="Max entries per pak to print")
    p_list.add_argument("--only-matching-paks", action="store_true")
    p_list.set_defaults(func=cmd_list)

    p_ext = sub.add_parser("extract", help="Extract matching entries from .pak or .obb")
    p_ext.add_argument("input", help="File or directory containing .pak / .obb")
    p_ext.add_argument("--grep", help="Regex filter on entry path")
    p_ext.add_argument("--out", required=True, help="Output directory")
    p_ext.add_argument("-v", "--verbose", action="store_true")
    p_ext.set_defaults(func=cmd_extract)

    p_idx = sub.add_parser("index", help="Write JSON manifest of all entries")
    p_idx.add_argument("input", help="File or directory containing .pak / .obb")
    p_idx.add_argument("--out", required=True, help="Output JSON path")
    p_idx.set_defaults(func=cmd_index)

    p_pack = sub.add_parser("pack", help="Pack a directory into a UE 4.25 Pak v9 file")
    p_pack.add_argument("src", help="Source directory to pack")
    p_pack.add_argument("--out", required=True, help="Output .pak path")
    p_pack.add_argument("--mount", default="../../../", help="Pak mount point (default: ../../../)")
    p_pack.add_argument("--compress", action="store_true", help="Enable Zlib compression")
    p_pack.add_argument("--obb", help="Optional output STORE .obb path wrapping the .pak")
    p_pack.set_defaults(func=cmd_pack)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
