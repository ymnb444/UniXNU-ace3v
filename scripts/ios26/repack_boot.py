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
import hmac
import json
import re
import struct
import sys
import uuid
import zipfile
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


PAYLOADS_DIR = '/EFI/UniXNU/Payloads/'


def kernel_is_split(fat: Fat32):
    return '/efi/unixnu/payloads/kernel.macho.0' in fat.list_files()


def extract_kernel(fat: Fat32):
    base = PAYLOADS_DIR
    if kernel_is_split(fat):
        return fat.read_file(base + 'kernel.macho.0') + fat.read_file(base + 'kernel.macho.1')
    return fat.read_file(base + 'kernel.macho')


def write_kernel_fat(fat: Fat32, km: bytes):
    if kernel_is_split(fat):
        b0, b1 = split_kernel(km)
        fat.replace_existing(PAYLOADS_DIR + 'kernel.macho.0', b0)
        fat.replace_existing(PAYLOADS_DIR + 'kernel.macho.1', b1)
    else:
        fat.replace_existing(PAYLOADS_DIR + 'kernel.macho', km)
    if extract_kernel(Fat32(fat.to_bytes())) != km:
        raise RuntimeError('FAT32 round-trip verification failed: kernel.macho mismatch!')


def kernel_text_section_range(km: bytes):
    """Locate __text file offset/size of com.apple.kernel inside a fileset Mach-O (or plain Mach-O)."""
    magic, cpu, _sub, kind = struct.unpack_from('<4I', km, 0)
    if magic != 0xFEEDFACF:
        raise ValueError('Not a 64-bit Mach-O kernel')
    hdr = 0
    if kind == 12:  # MH_FILESET: find com.apple.kernel via LC_FILESET_ENTRY (0x80000035)
        off = 32
        ncmds = struct.unpack_from('<I', km, 16)[0]
        for _ in range(ncmds):
            cmd, csz = struct.unpack_from('<II', km, off)
            if cmd == 0x80000035:
                name_off = struct.unpack_from('<I', km, off + 24)[0]
                end = km.index(b'\0', off + name_off)
                if km[off + name_off:end] == b'com.apple.kernel':
                    hdr = struct.unpack_from('<Q', km, off + 16)[0]
                    break
            off += csz
        if not hdr:
            raise ValueError('LC_FILESET_ENTRY com.apple.kernel not found')
    off = hdr + 32
    ncmds = struct.unpack_from('<I', km, hdr + 16)[0]
    for _ in range(ncmds):
        cmd, csz = struct.unpack_from('<II', km, off)
        if cmd == 0x19:  # LC_SEGMENT_64
            seg = km[off + 8:off + 24].split(b'\0', 1)[0]
            nsects = struct.unpack_from('<I', km, off + 64)[0]
            so = off + 72
            for _s in range(nsects):
                sname = km[so:so + 16].split(b'\0', 1)[0]
                size = struct.unpack_from('<Q', km, so + 40)[0]
                foff = struct.unpack_from('<I', km, so + 48)[0]
                if sname == b'__text' and seg in (b'__TEXT_EXEC', b'__TEXT') and seg == b'__TEXT_EXEC':
                    return foff, size
                so += 80
        off += csz
    raise ValueError('__TEXT_EXEC __text section not found')


def seed_volume_uuid(seed: bytes):
    """Extract the single APFS volume UUID (APSB block bytes 240:256) from DBRDISK1 or raw APFS."""
    uuids = set()
    if seed[:8] == b'DBRDISK1':
        _m, ver, ps = struct.unpack_from('<8sII', seed, 0)
        logical, cnt = struct.unpack_from('<QQ', seed, 16)
        if ver != 1 or ps != 4096:
            raise ValueError(f'Unsupported DBRDISK1 header ver={ver} ps={ps}')
        cursor = 32 + cnt * 16
        for i in range(cnt):
            off, length = struct.unpack_from('<QQ', seed, 32 + i * 16)
            data = seed[cursor:cursor + length]
            cursor += length
            for at in range(0, len(data) - 4095, 4096):
                b = data[at:at + 4096]
                if b[32:36] == b'APSB':
                    uuids.add(str(uuid.UUID(bytes=b[240:256])).upper())
    else:
        for at in range(0, len(seed) - 4095, 4096):
            b = seed[at:at + 4096]
            if b[32:36] == b'APSB':
                uuids.add(str(uuid.UUID(bytes=b[240:256])).upper())
    if len(uuids) != 1:
        raise ValueError(f'Seed must contain exactly one APFS volume UUID, found {sorted(uuids)}')
    return next(iter(uuids))


UUID_RE = re.compile(rb'^[0-9A-F]{8}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{12}$')
KNOWN_DATA_UUID_PLACEHOLDERS = [
    b'292E72B9-7594-431D-ADBC-2D354CC918DD',
    b'18AB5557-DC2D-469B-8758-855E60F5B0DF',
]


def find_compiled_data_uuid(km: bytes, explicit_old: str = None):
    if explicit_old:
        b = explicit_old.upper().encode()
        if not UUID_RE.match(b):
            raise ValueError(f'Bad --old-data-uuid format: {explicit_old}')
        return b
    # XNU_OWNER_DATA_VOLUME_UUID literal sits immediately before "owner-staged-apps" in kern_exec.c cstrings.
    anchor = b'\x00owner-staged-apps\x00'
    at = km.find(anchor)
    if at >= 36:
        cand = km[at - 36:at]
        if UUID_RE.match(cand):
            return cand
    for ph in KNOWN_DATA_UUID_PLACEHOLDERS:
        if ph in km:
            return ph
    raise ValueError('Cannot locate compiled XNU_OWNER_DATA_VOLUME_UUID string in kernel; pass --old-data-uuid')


def verify_kernel_hmac_if_meta(fat: Fat32, km: bytes):
    """Verify corecrypto POST HMAC from crypto-hmac.json metadata; returns True if verified."""
    try:
        meta = json.loads(fat.read_file(PAYLOADS_DIR + 'kernel.macho.crypto-hmac.json'))
    except Exception:
        return None
    co, cb, ho = int(meta['code_file_offset'], 16), int(meta['code_bytes']), int(meta['hmac_file_offset'], 16)
    calc = hmac.digest(b'\0', km[co:co + cb], 'sha256')
    stored = km[ho:ho + 32]
    return calc == stored and calc.hex() == meta.get('hmac_sha256', stored.hex())


def sync_adt_ramdisk_marker(fat: Fat32, seed: bytes):
    """Match ADT /chosen/memory-map Ramdisk entry kind to the seed format.

    A DBRDISK1 compressed seed MUST be marked PackedRAMDisk so DarwinBoot unpacks it;
    raw APFS seeds MUST be marked RAMDisk. CI default board.toml writes RAMDisk while
    we embed the DBRDISK1 seed from split63, which otherwise boots XNU on a raw 1 MiB
    DBRDISK1 blob and hangs before console (frozen menu pixels left on screen).
    """
    adt_path = PAYLOADS_DIR + 'kernel.macho.adt'
    adt = bytearray(fat.read_file(adt_path))
    want_packed = seed[:8] == b'DBRDISK1'
    target = b'PackedRAMDisk\x00\x00\x00' if want_packed else b'RAMDisk' + b'\x00' * 9
    assert len(target) == 16
    idx = adt.find(b'memory-map\x00')
    if idx < 0:
        raise RuntimeError('ADT /chosen/memory-map property not found')
    # Property layout here: name 'memory-map\0' padded to 12 bytes, then 16-byte slot 0.
    slot_off = idx + 12
    cur = bytes(adt[slot_off:slot_off + 16])
    if cur.startswith(b'PackedRAMDisk\x00'):
        have_packed = True
    elif cur.startswith(b'RAMDisk\x00'):
        have_packed = False
    else:
        raise RuntimeError(f'Unexpected memory-map slot 0 bytes: {cur!r}')
    if have_packed != want_packed:
        adt[slot_off:slot_off + 16] = target
        fat.replace_existing(adt_path, bytes(adt))
        print(f'ADT memory-map slot0 fixed: {"RAMDisk" if have_packed else "RAMDisk(raw)"} -> '
              f'{"PackedRAMDisk" if want_packed else "RAMDisk"} (matches {"DBRDISK1" if want_packed else "raw"} seed)')


def bind_kernel_to_seed(fat: Fat32, old_data_uuid: str = None):
    """Make kernel's XNU_OWNER_DATA_VOLUME_UUID equal the embedded scratch-data.img volume UUID."""
    seed = fat.read_file(PAYLOADS_DIR + 'scratch-data.img')
    sync_adt_ramdisk_marker(fat, seed)
    suuid = seed_volume_uuid(seed)
    km = extract_kernel(fat)
    cur = find_compiled_data_uuid(km, old_data_uuid)
    print(f'Seed volume UUID: {suuid}; kernel current UUID: {cur.decode()}')
    if cur.decode() == suuid:
        ok = verify_kernel_hmac_if_meta(fat, km)
        if ok is False:
            raise RuntimeError('Kernel POST HMAC mismatch BEFORE patching; refusing to repack')
        print('Kernel Data UUID already matches seed (no byte patch needed).')
        return suuid

    # Refuse to touch anything inside the hashed __text section.
    ts_off, ts_len = kernel_text_section_range(km)
    hmac_ok_before = verify_kernel_hmac_if_meta(fat, km)
    if hmac_ok_before is False:
        raise RuntimeError('Kernel POST HMAC mismatch BEFORE patching; refusing to repack')
    cnt = km.count(cur)
    if cnt == 0 or cnt > 8:
        raise RuntimeError(f'Unexpected occurrence count {cnt} for kernel Data UUID {cur!r}')
    new_km = km.replace(cur, suuid.encode('ascii'))
    if len(new_km) != len(km):
        raise RuntimeError('UUID patch changed kernel length')
    for pos in [m.start() for m in re.finditer(re.escape(cur), km)]:
        if ts_off <= pos < ts_off + ts_len:
            raise RuntimeError(f'UUID string at {pos:#x} overlaps hashed __text [{ts_off:#x}, {ts_off + ts_len:#x})')
    if new_km[ts_off:ts_off + ts_len] != km[ts_off:ts_off + ts_len]:
        raise RuntimeError('__text code section changed during UUID patch')

    write_kernel_fat(fat, new_km)
    hmac_ok_after = verify_kernel_hmac_if_meta(fat, new_km)
    if hmac_ok_after is False:
        raise RuntimeError('Kernel POST HMAC failed AFTER UUID patch')
    # Keep metadata report's whole-file sha in sync (informational report, HMAC fields unchanged).
    try:
        meta = json.loads(fat.read_file(PAYLOADS_DIR + 'kernel.macho.crypto-hmac.json'))
        meta['kernel_sha256'] = hashlib.sha256(new_km).hexdigest()
        fat.replace_existing(PAYLOADS_DIR + 'kernel.macho.crypto-hmac.json',
                             (json.dumps(meta, indent=2) + '\n').encode('utf-8'))
    except KeyError:
        pass
    print(f'Patched kernel Data UUID ({cnt} site(s)) -> {suuid}; __text unchanged; HMAC verified={hmac_ok_after}')
    return suuid


def load_fat32_image_bytes(raw: bytes):
    """Slice a FAT32 filesystem out of a raw payload.img (FAT32 normally starts at offset 0)."""
    for off in range(0, min(len(raw), 4 << 20), 512):
        if raw[off + 82:off + 90] == b'FAT32   ' or raw[off + 54:off + 62] == b'FAT32   ':
            bps = struct.unpack_from('<H', raw, off + 11)[0]
            tot = struct.unpack_from('<I', raw, off + 32)[0]
            psize = tot * bps if tot and bps == 512 else 160 << 20
            if off + psize <= len(raw):
                return raw[off:off + psize]
            return raw[off:]
    raise ValueError('FAT32 BPB not found in payload image')


def fat32_bytes_from_artifact(zip_path: Path):
    with zipfile.ZipFile(zip_path, 'r') as zf:
        matches = [n for n in zf.namelist()
                   if n.replace('\\', '/').endswith('/payload/payload.img') or n == 'payload/payload.img']
        if not matches:
            raise ValueError(f'No payload/payload.img inside {zip_path}; entries sample: {zf.namelist()[:10]}')
        if len(matches) > 1:
            matches.sort(key=len)
        raw = zf.read(matches[0])
        print(f'Read {matches[0]} from artifact zip ({len(raw):,} bytes)')
        return load_fat32_image_bytes(raw)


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
    ap.add_argument('--base', type=Path, default=Path(r'C:\Users\Administrator\WorkBuddy\2026-12-31-01-26-52\assets\ios26\boot_ace3v_ios26_split63.img'),
                    help='base boot image (default: split63)')
    ap.add_argument('--kernel', type=Path, help='new full kernel.macho (will be split into .0/.1 if FAT uses split layout)')
    ap.add_argument('--ci-artifact', type=Path,
                    help='downloaded GitHub artifact .zip: use its payload/payload.img FAT32 (.adt/toml/trustcache all fresh), '
                         'then auto-sync seed from --base and bind kernel Data UUID')
    ap.add_argument('--payload-img', type=Path,
                    help='raw CI/local payload.img: use its FAT32 contents (same as --ci-artifact but uncompressed file)')
    ap.add_argument('--seed', type=Path, help='Data seed file (scratch-data.img) to embed; overrides default seed sync')
    ap.add_argument('--no-seed-sync', action='store_true',
                    help='when using --ci-artifact/--payload-img, do NOT copy seed from --base into the new FAT32')
    ap.add_argument('--no-uuid-bind', action='store_true', help='skip automatic kernel Data UUID <-> seed UUID alignment')
    ap.add_argument('--old-data-uuid', help='explicit current kernel Data UUID string to replace (auto-detected by default)')
    ap.add_argument('--replace', '--set-file', action='append', default=[], metavar='FAT_PATH=LOCAL_FILE',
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
    base_fat = Fat32(parts['payload'])

    if args.extract_kernel:
        km = extract_kernel(base_fat)
        args.extract_kernel.parent.mkdir(parents=True, exist_ok=True)
        args.extract_kernel.write_bytes(km)
        print(f'Extracted kernel.macho: {len(km)} bytes sha256={hashlib.sha256(km).hexdigest()} -> {args.extract_kernel}')
    if args.extract_payload:
        args.extract_payload.parent.mkdir(parents=True, exist_ok=True)
        args.extract_payload.write_bytes(parts['payload'])
        print(f'Extracted payload.img ({len(parts["payload"])} bytes) -> {args.extract_payload}')
    if (args.extract_kernel or args.extract_payload) and not (
        args.kernel or args.replace or args.arg or args.del_arg or args.out or args.ci_artifact or args.payload_img or args.seed
    ):
        return

    if args.ci_artifact and args.payload_img:
        sys.exit('Use only one of --ci-artifact or --payload-img')

    expected_kernel = None
    if args.ci_artifact:
        fat = Fat32(fat32_bytes_from_artifact(args.ci_artifact))
    elif args.payload_img:
        fat = Fat32(load_fat32_image_bytes(args.payload_img.read_bytes()))
    else:
        fat = Fat32(parts['payload'])

    # Seed handling: with a fresh CI payload.img, scratch-data.img is the useless 32 MiB zero dummy; replace it.
    seed_path = None
    if args.seed:
        seed_bytes = args.seed.read_bytes()
        fat.replace_existing(PAYLOADS_DIR + 'scratch-data.img', seed_bytes)
        seed_path = f'file {args.seed}'
    elif (args.ci_artifact or args.payload_img) and not args.no_seed_sync:
        seed_bytes = base_fat.read_file(PAYLOADS_DIR + 'scratch-data.img')
        suuid_check = seed_volume_uuid(seed_bytes)
        fat.replace_existing(PAYLOADS_DIR + 'scratch-data.img', seed_bytes)
        seed_path = f'--base seed (volume {suuid_check})'
        print(f'Synced seed from --base into new payload ({len(seed_bytes):,} bytes, APFS UUID {suuid_check})')

    if args.kernel:
        km = args.kernel.read_bytes()
        print(f'New kernel.macho: {len(km):,} bytes')
        write_kernel_fat(fat, km)
        expected_kernel = km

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

    if not args.no_uuid_bind:
        try:
            bind_kernel_to_seed(fat, args.old_data_uuid)
        except Exception as e:
            sys.exit(f'Data seed / kernel UUID binding check failed: {e}')

    if expected_kernel is not None:
        expected_kernel = extract_kernel(fat)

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
    if expected_kernel is not None and extract_kernel(Fat32(chk['payload'])) != expected_kernel:
        sys.exit('Verification failed: repacked kernel.macho mismatch')
    if seed_path is not None:
        out_seed = Fat32(chk['payload']).read_file(PAYLOADS_DIR + 'scratch-data.img')
        in_seed = Fat32(fat.to_bytes()).read_file(PAYLOADS_DIR + 'scratch-data.img')
        if out_seed != in_seed:
            sys.exit('Verification failed: embedded scratch-data.img changed')

    print(f'Packed & verified: {out_path} ({len(out_bytes):,} bytes, sha256={hashlib.sha256(out_bytes).hexdigest()})')


if __name__ == '__main__':
    main()
