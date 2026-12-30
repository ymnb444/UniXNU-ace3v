#!/usr/bin/env python3
"""Pure-Python local repacker for Ace 3V UniXNU iOS 26 boot images.

Replaces files inside the embedded FAT32 payload.img (or swaps a new kernel.macho,
split into kernel.macho.0 / kernel.macho.1 exactly like payload.py does) WITHOUT
rebuilding XNU, firmware, or downloading/rebuilding a 14 GB root image. Runs on
Windows with stdlib only in about 1-3 seconds.

Layout of UniXNU's split63 boot image (Android boot header v4, header_size=0x630):
  0x0000..0x1000          boot v4 header (kernel_size at offset 8)
  0x1000                  gzip( BootShim[0x200] + UEFI FD[0x300000] + payload.img[0xa000000] )
  immediately after gz    appended device tree (magic d00dfeed), padded to 4096
  page-aligned after      v4 4096-byte signature block (all zeros)
"""
import argparse
import gzip
import hashlib
import json
import struct
import sys
import zlib
from pathlib import Path

PAGE = 4096
SHIM_SIZE = 0x200
FD_SIZE = 0x300000
PAYLOAD_OFFSET = SHIM_SIZE + FD_SIZE  # 0x300200


def align(n, a=PAGE):
    return (n + a - 1) // a * a


# ----------------------------- FAT32 -----------------------------

class Fat32:
    def __init__(self, image: bytes):
        self.img = bytearray(image)
        b = self.img
        self.bps = struct.unpack_from('<H', b, 11)[0]
        self.spc = b[13]
        self.rsvd, self.nfats = struct.unpack_from('<HB', b, 14)
        self.fatsz = struct.unpack_from('<I', b, 36)[0]
        self.root_clus = struct.unpack_from('<I', b, 44)[0]
        self.fat_off = self.rsvd * self.bps
        self.fat_bytes = self.fatsz * self.bps
        self.clus_bytes = self.bps * self.spc
        self.data_off = (self.rsvd + self.nfats * self.fatsz) * self.bps
        if self.bps != 512:
            raise ValueError(f'Unsupported FAT sector size {self.bps}')

    def _fat_get(self, c):
        return struct.unpack_from('<I', self.img, self.fat_off + c * 4)[0] & 0x0FFFFFFF

    def _fat_set_all(self, c, val):
        for k in range(self.nfats):
            off = self.fat_off + k * self.fat_bytes + c * 4
            old = struct.unpack_from('<I', self.img, off)[0]
            struct.pack_into('<I', self.img, off, (old & 0xF0000000) | (val & 0x0FFFFFFF))

    def chain(self, clus):
        out = []
        seen = set()
        while clus and 2 <= clus < 0x0FFFFFF8:
            if clus in seen:
                raise ValueError(f'FAT loop at cluster {clus}')
            seen.add(clus)
            out.append(clus)
            clus = self._fat_get(clus)
        return out

    def _read_chain(self, clus):
        parts = []
        for c in self.chain(clus):
            s = self.data_off + (c - 2) * self.clus_bytes
            parts.append(bytes(self.img[s:s + self.clus_bytes]))
        return b''.join(parts)

    def _write_chain(self, clus, data):
        ch = self.chain(clus)
        need = align(len(data), self.clus_bytes)
        if len(ch) * self.clus_bytes < need:
            raise ValueError('Directory chain too small for in-place write')
        for i, c in enumerate(ch):
            s = self.data_off + (c - 2) * self.clus_bytes
            self.img[s:s + self.clus_bytes] = data[i * self.clus_bytes:(i + 1) * self.clus_bytes]

    @staticmethod
    def _lfn_checksum(short11):
        s = 0
        for ch in short11:
            s = ((s >> 1) | ((s & 1) << 7)) & 0xFF
            s = (s + ch) & 0xFF
        return s

    def _entries(self, dir_clus):
        data = self._read_chain(dir_clus)
        out = []
        lfn = {}
        lfn_slots = []
        for off in range(0, len(data), 32):
            ent = data[off:off + 32]
            if ent[0] == 0:
                break
            if ent[0] == 0xE5:
                lfn = {}
                lfn_slots = []
                continue
            if ent[11] == 0x0F:
                lfn[ent[0] & 0x1F] = ent[1:11] + ent[14:26] + ent[28:32]
                lfn_slots.append((off, ent[0]))
                continue
            lname = ''
            if lfn:
                raw = b''.join(lfn[k] for k in sorted(lfn))
                lname = raw.decode('utf-16le', 'replace').split('\uffff')[0].split('\x00')[0]
            short = ent[0:8].decode('latin1').rstrip() + (
                '.' + ent[8:11].decode('latin1').rstrip() if ent[8:11].strip() else '')
            name = lname or short
            hi = struct.unpack_from('<H', ent, 20)[0]
            lo = struct.unpack_from('<H', ent, 26)[0]
            cl = (hi << 16) | lo
            sz = struct.unpack_from('<I', ent, 28)[0]
            attr = ent[11]
            is_dir = bool(attr & 0x10)
            if not (attr & 0x08):
                out.append({
                    'name': name, 'short': short, 'attr': attr, 'dir': is_dir,
                    'clus': cl, 'size': sz, 'off': off,
                    'lfn_count': len(lfn_slots),
                })
            lfn = {}
            lfn_slots = []
        return out

    def list_files(self):
        res = {}

        def walk(clus, prefix, depth):
            if depth > 6:
                return
            for e in self._entries(clus):
                if e['name'] in ('.', '..'):
                    continue
                p = f'{prefix}/{e["name"]}'
                res[p.lower()] = (p, e)
                if e['dir'] and e['clus']:
                    walk(e['clus'], p, depth + 1)

        walk(self.root_clus, '', 0)
        return res

    def read_file(self, path):
        files = self.list_files()
        key = '/' + path.replace('\\', '/').lstrip('/').lower()
        if key not in files:
            raise KeyError(f'{path} not found in FAT32; available: {[p for p, _ in files.values()]}')
        _, e = files[key]
        if e['dir'] or not e['clus']:
            return b''
        return self._read_chain(e['clus'])[:e['size']]

    def _dir_data_and_off(self, parent_clus, local_off):
        # Map byte offset inside directory stream to absolute image offset.
        ch = self.chain(parent_clus)
        byte_off = local_off
        for c in ch:
            if byte_off < self.clus_bytes:
                return self.data_off + (c - 2) * self.clus_bytes + byte_off
            byte_off -= self.clus_bytes
        raise ValueError('dir entry offset outside chain')

    def _find_entry_with_parent(self, path):
        norm = '/' + path.replace('\\', '/').lstrip('/').lower()
        parent = self.root_clus

        def find_in(clus):
            entries = self._entries(clus)
            return entries

        cur = self.root_clus
        prefix_parts = norm.split('/')[1:]
        for idx, part in enumerate(prefix_parts):
            entries = find_in(cur)
            matches = [(i, e) for i, e in enumerate(entries) if e['name'].lower() == part]
            if not matches:
                raise KeyError(f'Component {part} of {path} not found')
            i, e = matches[0]
            if idx == len(prefix_parts) - 1:
                return cur, entries, i, e
            cur = e['clus']
        raise KeyError(path)

    def _free_chain(self, clus):
        for c in self.chain(clus):
            self._fat_set_all(c, 0)
            s = self.data_off + (c - 2) * self.clus_bytes
            self.img[s:s + self.clus_bytes] = b'\x00' * self.clus_bytes

    def _alloc_chain(self, n_clusters):
        fat_entries = self.fat_bytes // 4
        out = []
        c = 3
        while len(out) < n_clusters and c < fat_entries:
            if self._fat_get(c) == 0:
                out.append(c)
            c += 1
        if len(out) != n_clusters:
            raise RuntimeError(f'Not enough free FAT32 clusters: need {n_clusters}, got {len(out)}')
        for i, cl in enumerate(out):
            nxt = out[i + 1] if i + 1 < len(out) else 0x0FFFFFFF
            self._fat_set_all(cl, nxt)
        return out

    def replace_existing(self, path, data):
        parent_clus, entries, idx, e = self._find_entry_with_parent(path)
        if e['dir']:
            raise ValueError(f'{path} is a directory')
        # Free all old clusters first so space is immediately reusable.
        if e['clus']:
            self._free_chain(e['clus'])
        data = bytes(data)
        n = max(1, (len(data) + self.clus_bytes - 1) // self.clus_bytes) if data else 0
        ch = self._alloc_chain(n) if n else []
        for i, cl in enumerate(ch):
            s = self.data_off + (cl - 2) * self.clus_bytes
            chunk = data[i * self.clus_bytes:(i + 1) * self.clus_bytes]
            self.img[s:s + self.clus_bytes] = chunk.ljust(self.clus_bytes, b'\x00')
        abs_off = self._dir_data_and_off(parent_clus, e['off'])
        new_clus = ch[0] if ch else 0
        struct.pack_into('<H', self.img, abs_off + 20, (new_clus >> 16) & 0xFFFF)
        struct.pack_into('<H', self.img, abs_off + 26, new_clus & 0xFFFF)
        struct.pack_into('<I', self.img, abs_off + 28, len(data))

    def to_bytes(self):
        return bytes(self.img)


# ----------------------------- Boot image -----------------------------

def unpack_boot(path):
    data = Path(path).read_bytes()
    if data[:8] != b'ANDROID!':
        raise ValueError('Not an ANDROID! boot image')
    ksize, rsize, _osv, hdr_sz = struct.unpack_from('<4I', data, 8)
    ver = struct.unpack_from('<I', data, 40)[0]
    if ver != 4 or hdr_sz != 0x630:
        raise ValueError(f'Expected boot header v4 (hdr_sz=0x630), got ver={ver} hdr_sz={hdr_sz:#x}')
    start = align(hdr_sz)
    hdr_page = bytearray(data[:start])
    kbuf = data[start:start + ksize]
    z = zlib.decompressobj(16 + zlib.MAX_WBITS)
    raw = z.decompress(kbuf)
    if not z.eof:
        raise ValueError('Truncated gzip stream in kernel section')
    # Find appended DTB: either inside kernel field after gzip (unused_data) or right after gzip.
    after_gz = data[start + len(kbuf) - len(z.unused_data):start + ksize] + data[start + ksize:]
    # Simpler and exact: gzip ends at (start + (len(kbuf) - len(z.unused_data))).
    gz_consumed = ksize - len(z.unused_data)
    after_gz = data[start + gz_consumed:]
    dtb = None
    for cand in (z.unused_data, after_gz):
        idx = cand.find(b'\xd0\x0d\xfe\xed')
        if idx >= 0:
            totalsz = struct.unpack_from('>I', cand, idx + 4)[0]
            if 0 < totalsz <= len(cand) - idx and cand[idx:idx + 4] == b'\xd0\x0d\xfe\xed':
                dtb = cand[idx:idx + totalsz]
                break
    if dtb is None:
        raise ValueError('Appended DTB (d00dfeed) not found')
    payload = None
    if len(raw) >= PAYLOAD_OFFSET + 512 and (
        raw[PAYLOAD_OFFSET + 82:PAYLOAD_OFFSET + 90] == b'FAT32   '
        or raw[PAYLOAD_OFFSET + 54:PAYLOAD_OFFSET + 62] == b'FAT32   '
    ):
        # FAT32 volume size from BPB: totSec32 (offset 32) * bps (offset 11).
        bps = struct.unpack_from('<H', raw, PAYLOAD_OFFSET + 11)[0]
        tot_sec32 = struct.unpack_from('<I', raw, PAYLOAD_OFFSET + 32)[0]
        psize = tot_sec32 * bps if tot_sec32 else (160 << 20)
        if PAYLOAD_OFFSET + psize <= len(raw):
            payload = raw[PAYLOAD_OFFSET:PAYLOAD_OFFSET + psize]
        elif PAYLOAD_OFFSET + (160 << 20) <= len(raw):
            payload = raw[PAYLOAD_OFFSET:PAYLOAD_OFFSET + (160 << 20)]
    return {
        'hdr_page': bytes(hdr_page), 'raw': raw, 'dtb': dtb, 'payload': payload,
        'payload_size': len(payload) if payload is not None else 0,
    }


def split_kernel(km: bytes):
    half = (len(km) + 1) // 2
    return [km[:half], km[half:]]


def extract_kernel(fat: Fat32):
    base = '/EFI/UniXNU/Payloads/'
    b0 = fat.read_file(base + 'kernel.macho.0')
    b1 = fat.read_file(base + 'kernel.macho.1')
    return b0 + b1


def build_boot_from_parts(hdr_page, raw, dtb):
    gz = gzip.compress(raw, mtime=0)
    kernel_part = gz + dtb
    hdr = bytearray(hdr_page)
    struct.pack_into('<I', hdr, 8, len(kernel_part))   # kernel_size = len(gz + dtb), standard bootimg.py
    struct.pack_into('<I', hdr, 12, 0)                 # ramdisk_size = 0
    kpad = align(len(kernel_part)) - len(kernel_part)
    # Boot v4: 4096-byte zero signature block follows the page-aligned ramdisk (empty here).
    out = bytes(hdr) + kernel_part + b'\x00' * (kpad + 4096)
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--base', type=Path, default=Path(r'C:\Users\Administrator\Doubao\chats\2026-12-21\new-chat-32\ios26\boot_ace3v_ios26_split63.img'),
                    help='base boot image (default: split63)')
    ap.add_argument('--kernel', type=Path, help='new full kernel.macho (will be split into .0/.1)')
    ap.add_argument('--replace', action='append', default=[], metavar='FAT_PATH=LOCAL_FILE',
                    help='replace an arbitrary file inside embedded payload.img')
    ap.add_argument('--arg', action='append', default=[], metavar='NAME[=VAL]',
                    help='set/override a kernel boot argument in unixnu.toml args')
    ap.add_argument('--del-arg', action='append', default=[], metavar='NAME', help='remove kernel boot argument')
    ap.add_argument('--out', type=Path, help='output boot.img path')
    ap.add_argument('--extract-kernel', type=Path, help='only extract current kernel.macho to this file')
    ap.add_argument('--extract-payload', type=Path, help='only extract current FAT32 payload.img to this file')
    args = ap.parse_args()

    parts = unpack_boot(args.base)
    if parts['payload'] is None:
        sys.exit('Embedded FAT32 payload.img not found at expected offset')

    fat = Fat32(parts['payload'])
    if args.extract_kernel:
        km = extract_kernel(fat)
        args.extract_kernel.parent.mkdir(parents=True, exist_ok=True)
        args.extract_kernel.write_bytes(km)
        print(f'Extracted kernel.macho: {len(km)} bytes sha256={hashlib.sha256(km).hexdigest()} -> {args.extract_kernel}')
    if args.extract_payload:
        args.extract_payload.parent.mkdir(parents=True, exist_ok=True)
        args.extract_payload.write_bytes(parts['payload'])
        print(f'Extracted payload.img ({len(parts["payload"])} bytes) -> {args.extract_payload}')
    if (args.extract_kernel or args.extract_payload) and not (args.kernel or args.replace or args.arg or args.del_arg or args.out):
        return

    fat = Fat32(parts['payload'])
    if args.kernel:
        km = args.kernel.read_bytes()
        b0, b1 = split_kernel(km)
        print(f'New kernel.macho: {len(km):,} bytes -> .0 {len(b0):,} + .1 {len(b1):,}')
        fat.replace_existing('/EFI/UniXNU/Payloads/kernel.macho.0', b0)
        fat.replace_existing('/EFI/UniXNU/Payloads/kernel.macho.1', b1)
        # Verify immediately after writing FAT.
        chk = extract_kernel(Fat32(fat.to_bytes()))
        if chk != km:
            sys.exit('FAT32 round-trip verification failed: kernel.macho mismatch!')

    for spec in args.replace:
        if '=' not in spec:
            sys.exit(f'--replace expects FAT_PATH=LOCAL_FILE, got {spec!r}')
        fat_path, local_file = spec.split('=', 1)
        fat.replace_existing(fat_path, Path(local_file).read_bytes())

    if args.arg or args.del_arg:
        toml_text = fat.read_file('/EFI/UniXNU/unixnu.toml').decode('utf-8')
        lines = toml_text.splitlines()
        new_lines = []
        found_args = False
        for ln in lines:
            if ln.startswith('args = '):
                found_args = True
                q1 = ln.find('"')
                q2 = ln.rfind('"')
                cur = ln[q1 + 1:q2].split()
                kv = {}
                order = []
                for tok in cur:
                    if '=' in tok:
                        k, v = tok.split('=', 1)
                    else:
                        k, v = tok, None
                    if k not in kv:
                        order.append(k)
                    kv[k] = v
                for k in args.del_arg:
                    kv.pop(k, None)
                    if k in order:
                        order.remove(k)
                for spec in args.arg:
                    if '=' in spec:
                        k, v = spec.split('=', 1)
                    else:
                        k, v = spec, None
                    if k not in kv:
                        order.append(k)
                    kv[k] = v
                merged = ' '.join(k if kv[k] is None else f'{k}={kv[k]}' for k in order)
                new_lines.append(f'args = "{merged}"')
            else:
                new_lines.append(ln)
        if not found_args:
            sys.exit('args = line not found in unixnu.toml')
        fat.replace_existing('/EFI/UniXNU/unixnu.toml', ('\n'.join(new_lines) + '\n').encode('utf-8'))

    raw = bytearray(parts['raw'])
    new_pay = fat.to_bytes()
    raw[PAYLOAD_OFFSET:PAYLOAD_OFFSET + len(new_pay)] = new_pay
    out_bytes = build_boot_from_parts(parts['hdr_page'], bytes(raw), parts['dtb'])

    out_path = args.out or Path('boot_ace3v_ios26_local.img')
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(out_bytes)

    # Final independent verification of the packed boot image.
    chk = unpack_boot(out_path)
    if chk['dtb'] != parts['dtb']:
        sys.exit('Verification failed: DTB changed')
    if chk['raw'][:PAYLOAD_OFFSET] != parts['raw'][:PAYLOAD_OFFSET]:
        sys.exit('Verification failed: Shim or UEFI FD changed')
    if args.kernel and extract_kernel(Fat32(chk['payload'])) != args.kernel.read_bytes():
        sys.exit('Verification failed: repacked kernel.macho mismatch')

    print(f'Packed & verified: {out_path} ({len(out_bytes):,} bytes, sha256={hashlib.sha256(out_bytes).hexdigest()})')


if __name__ == '__main__':
    main()
