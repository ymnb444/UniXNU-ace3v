#!/usr/bin/env python3
"""Safely ensure kext block-iterateObjects calls bind to OSDictionary::iterateObjects(block).

Resolves the real block overload address from the Mach-O symbol table instead of
hardcoding addresses that drift between kernel builds, and only rewrites external
BL instructions that still point at legacy stale hardcoded targets. Idempotent.
"""
import struct
import sys
from pathlib import Path

BLOCK_SYM = '__ZN12OSDictionary14iterateObjectsEU13block_pointerFbPK8OSSymbolP8OSObjectE'
LEGACY_STALE = {0xfffffff00adb9820, 0xfffffff00adb9740, 0xfffffff00adb9760}


def u32(b, o):
    return struct.unpack_from('<I', b, o)[0]


def parse_macho(data, base_off=0):
    assert u32(data, base_off) == 0xfeedfacf, 'not a 64-bit Mach-O'
    ncmds = u32(data, base_off + 16)
    off = base_off + 32
    segs, symtab = [], None
    for _ in range(ncmds):
        cmd, cmdsize = u32(data, off), u32(data, off + 4)
        if cmd == 0x19:  # LC_SEGMENT_64
            name = data[off+8:off+24].split(b'\0', 1)[0].decode()
            va, vs, fo, fs = struct.unpack_from('<QQQQ', data, off + 24)
            segs.append((name, va, vs, fo, fs))
        elif cmd == 0x2:  # LC_SYMTAB
            symtab = struct.unpack_from('<IIII', data, off + 8)
        elif cmd == 0x35 or cmd == 0x80000035:  # LC_FILESET_ENTRY
            pass
        off += cmdsize
    return segs, symtab


def iter_exec_segments(data):
    """Yield (va, fileoff, size) for executable segments (handles MH_FILESET containers)."""
    segs, _ = parse_macho(data)
    ncmds = u32(data, 16)
    off = 32
    has_fileset = False
    entries = []
    for _ in range(ncmds):
        cmd, cmdsize = u32(data, off), u32(data, off + 4)
        if cmd in (0x35, 0x80000035):
            has_fileset = True
            fo = struct.unpack_from('<Q', data, off + 16)[0]
            entries.append(fo)
        off += cmdsize
    if has_fileset:
        for fo in entries:
            if u32(data, fo) != 0xfeedfacf:
                continue
            esegs, _ = parse_macho(data, fo)
            for nm, va, vs, sfo, sfs in esegs:
                if nm in ('__TEXT_EXEC', '__TEXT') and vs > 0:
                    yield va, sfo, min(vs, sfs)
    else:
        for nm, va, vs, sfo, sfs in segs:
            if nm in ('__TEXT_EXEC', '__TEXT') and vs > 0:
                yield va, sfo, min(vs, sfs)


def find_block_symbol(data):
    """Find BLOCK_SYM inside an executable segment of its owning symbol table."""
    candidates = []
    segs, symtab = parse_macho(data)
    if symtab:
        candidates.append((segs, symtab))
    ncmds = u32(data, 16)
    off = 32
    for _ in range(ncmds):
        cmd, cmdsize = u32(data, off), u32(data, off + 4)
        if cmd in (0x35, 0x80000035):
            fo = struct.unpack_from('<Q', data, off + 16)[0]
            if u32(data, fo) == 0xfeedfacf:
                esegs, esymtab = parse_macho(data, fo)
                if esymtab:
                    candidates.append((esegs, esymtab))
        off += cmdsize

    exec_ranges = []
    for segs, _ in candidates:
        for nm, va, vs, _, _ in segs:
            if nm == '__TEXT_EXEC' and vs > 0:
                exec_ranges.append((va, va + vs))

    hits = []
    for segs, (symoff, nsyms, stroff, _) in candidates:
        for i in range(nsyms):
            strx, kind, sect, desc, val = struct.unpack_from('<IBBHQ', data, symoff + i * 16)
            if not strx or not val:
                continue
            end = data.find(b'\0', stroff + strx)
            name = data[stroff + strx:end].decode('utf-8', errors='replace')
            if name == BLOCK_SYM:
                if any(a <= val < b for a, b in exec_ranges):
                    hits.append(val)
    hits = sorted(set(hits))
    if len(hits) != 1:
        raise SystemExit(f'Expected unique {BLOCK_SYM} inside __TEXT_EXEC, got {[hex(x) for x in hits]}')
    return hits[0]


def main():
    if len(sys.argv) != 2:
        raise SystemExit('Usage: fix_osdictionary.py <kernel.macho>')
    p = Path(sys.argv[1])
    data = bytearray(p.read_bytes())
    target = find_block_symbol(data)
    stale = {x for x in LEGACY_STALE if x != target}

    patched = 0
    for va, sfo, vs in iter_exec_segments(data):
        # Collect bytearray slice to scan quickly
        chunk = bytes(data[sfo:sfo + vs])
        for i in range(0, vs - 3, 4):
            w = struct.unpack_from('<I', chunk, i)[0]
            if (w & 0xfc000000) != 0x94000000:  # BL imm26 only
                continue
            imm = w & 0x3ffffff
            if imm & 0x2000000:
                imm -= 0x4000000
            pc = va + i
            t = (pc + imm * 4) & 0xffffffffffffffff
            if t in stale and target not in stale:
                new_imm = (target - pc) // 4
                assert (target - pc) % 4 == 0 and -(1 << 25) <= new_imm < (1 << 25)
                struct.pack_into('<I', data, sfo + i, 0x94000000 | (new_imm & 0x3ffffff))
                patched += 1

    if patched:
        p.write_bytes(data)
    print(f'[ios26-patch] OSDictionary::iterateObjects(block) target=0x{target:x}: '
          f'{patched} legacy stale sites patched (0 means already clean)')


if __name__ == '__main__':
    main()
