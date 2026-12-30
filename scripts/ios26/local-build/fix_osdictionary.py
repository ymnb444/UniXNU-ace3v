#!/usr/bin/env python3
"""Extracted verbatim from UniXNU-ci ace3v-kernel-ios26.yml."""
import struct, sys
from pathlib import Path

p = Path(sys.argv[1])
data = bytearray(p.read_bytes())
OLD = 0xfffffff00adb9740  # OSDictionary::iterateObjects(void *, fn) 2-arg overload (never sets x2)
NEW = 0xfffffff00adb9820  # OSDictionary::iterateObjects(block): x19=x1, tail to 0xadb98cc which braas [block,#0x10]; 0xadb9800 was the epilogue of the fn at 0xadb9760 (retab with wrong frame)
sites = [
    0xfffffff008d34760, 0xfffffff009a02af4, 0xfffffff009a240a4, 0xfffffff009a6da70,
    0xfffffff009b13c2c, 0xfffffff009b13ec0, 0xfffffff009b4316c, 0xfffffff009b43320,
    0xfffffff009b433ec, 0xfffffff009b4502c, 0xfffffff009b450ac, 0xfffffff009b45350,
    0xfffffff009b453d0, 0xfffffff009b45b30, 0xfffffff009c6d8f4, 0xfffffff009c81358,
    0xfffffff009c8224c, 0xfffffff009c9ece4, 0xfffffff009ce3688, 0xfffffff009ec8f58,
    0xfffffff009ecd204, 0xfffffff009ecd7e8, 0xfffffff009edbc34, 0xfffffff00a324b38,
    0xfffffff00a32597c, 0xfffffff00a428698,
]
ncmds = struct.unpack_from('<I', data, 16)[0]
off = 32
segs = []
for _ in range(ncmds):
    cmd, cmdsize = struct.unpack_from('<II', data, off)
    if cmd == 0x19:
        name = data[off+8:off+24].split(b'\0', 1)[0].decode()
        va, vs, fo, fs = struct.unpack_from('<QQQQ', data, off+24)
        segs.append((name, va, vs, fo, fs))
    off += cmdsize
def fileoff(va):
    for name, sva, svs, sfo, sfs in segs:
        if sva <= va < sva + svs:
            return name, sfo + (va - sva)
    raise SystemExit(f'VA {va:#x} not in any segment')
ALT = 0xfffffff00adb9760  # the display-enabled prelink binds the sites to OLD+0x20 instead of OLD
patched = 0
unexpected = 0
for site in sites:
    seg, fo = fileoff(site)
    w = struct.unpack_from('<I', data, fo)[0]
    expect = 0x94000000 | (((OLD - site) >> 2) & 0x3ffffff)
    alt = 0x94000000 | (((ALT - site) >> 2) & 0x3ffffff)
    neww = 0x94000000 | (((NEW - site) >> 2) & 0x3ffffff)
    if w == neww:
        continue
    if w != expect and w != alt:
        print(f'[ios26-patch] site {site:#x} ({seg}): unexpected word {w:#010x} (old {expect:#010x}, alt {alt:#010x}); patching to NEW anyway')
        unexpected += 1
    struct.pack_into('<I', data, fo, neww)
    patched += 1
print(f'[ios26-patch] OSDictionary::iterateObjects sites: {patched} patched, {unexpected} unexpected, {len(sites)-patched} already new')
p.write_bytes(data)
print(f'[ios26-patch] OSDictionary::iterateObjects block-overload fix: {patched} sites patched')
