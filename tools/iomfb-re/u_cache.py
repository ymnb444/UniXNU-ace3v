import struct, mmap, pickle, bisect
from capstone import Cs, CS_ARCH_ARM64, CS_MODE_ARM

IMG = r"D:/unixnu-assets/ios26/userdata-root-ios26.img"
_g = pickle.load(open(r"D:/unixnu-build/logs/dyld_global_index.pkl", "rb"))
_f = open(IMG, "rb")
mm = mmap.mmap(_f.fileno(), 0, access=mmap.ACCESS_READ)
maps = []
for sc in _g["subcaches"]:
    for (a, sz, fo) in sc["maps"]:
        maps.append((a, a + sz, sc["h"] + fo, sc["h"]))
maps.sort()
_starts = [m[0] for m in maps]

def va2off(va, n=1):
    # find a mapping covering [va, va+n)
    i = bisect.bisect_right(_starts, va) - 1
    for j in range(max(0, i-4), min(len(maps), i+3)):
        a, b, d, h = maps[j]
        if a <= va and va + n <= b:
            return d + (va - a)
    # fallback single byte
    for a, b, d, h in maps:
        if a <= va and va + n <= b:
            return d + (va - a)
    return None

def rd(va, n):
    o = va2off(va, n)
    return mm[o:o+n] if o is not None else b""

def u64(va):
    b = rd(va, 8)
    return struct.unpack("<Q", b)[0] if len(b) == 8 else None

def u32(va):
    b = rd(va, 4)
    return struct.unpack("<I", b)[0] if len(b) == 4 else None

md = Cs(CS_ARCH_ARM64, CS_MODE_ARM)
md.skipdata = True

def disasm(lo, hi, resolve_adrp=True):
    code = rd(lo, hi - lo)
    regs = {}
    out = []
    for ins in md.disasm(code, lo):
        extra = ""
        if ins.mnemonic == "adrp":
            r, imm = ins.op_str.split(", ")
            regs[r] = int(imm.lstrip("#"), 16)
        elif ins.mnemonic in ("add", "ldr") and resolve_adrp:
            parts = [p.strip() for p in ins.op_str.split(",")]
            if len(parts) >= 3:
                br = parts[1].lstrip("[")
                ims = parts[2].rstrip("]!").lstrip("#")
                if br in regs and ims.startswith(("0x", "-")):
                    val = regs[br] + int(ims, 0)
                    if ins.mnemonic == "add":
                        extra = f" ; => {hex(val)}"
                        regs[parts[0]] = val
                    else:
                        extra = f" ; [{hex(val)}]"
        out.append(f"{hex(ins.address)}: {ins.mnemonic} {ins.op_str}{extra}")
    return out

def segs_of(lc_bytes):
    ncmds = struct.unpack_from("<I", lc_bytes, 16)[0]
    off = 32
    segs = []
    exports = None
    for _ in range(ncmds):
        cmd, sz = struct.unpack_from("<II", lc_bytes, off)
        if cmd == 0x19:
            nm = lc_bytes[off+8:off+24].rstrip(b"\0").decode()
            va, vs, fo, fs = struct.unpack_from("<QQQQ", lc_bytes, off+24)
            segs.append((nm, va, vs, fo, fs))
        elif cmd == 0x33:
            doff, dsize = struct.unpack_from("<II", lc_bytes, off+8)
            exports = (doff, dsize)
        off += sz
    return segs, exports

def parse_exports(lc_bytes, subcache_file_base_disk, text_va):
    # find segment containing export trie dataoff via fileoff of subcache mappings
    segs, exp = segs_of(lc_bytes)
    if not exp: return {}
    doff, dsize = exp
    # fileoff -> va mapping using subcache map entries: find map with file offset matching doff? Use LC_SEGMENT fileoff + vmaddr:
    # in subcache, disk file offset of segment == its fileoff in macho relative to subcache start? Usually fileoff in LC_SEGMENT is relative to subcache file start!
    data = None
    # find a va that maps to subcache disk offset subcache_file_base_disk + doff
    for a, b, d, h in maps:
        if h == subcache_file_base_disk and a <= (a) < b:
            pass
    # try mapping doff using maps of this subcache
    target_disk = subcache_file_base_disk + doff
    for a, b, d, h in maps:
        if d <= target_disk and target_disk + min(dsize, 64) <= d + (b - a):
            va = a + (target_disk - d)
            data = rd(va, dsize)
            if data: break
    if not data or len(data) < 16:
        return {}
    res = {}
    def uleb(pos):
        r = 0; s = 0
        while True:
            b = data[pos]; pos += 1
            r |= (b & 0x7f) << s
            if not (b & 0x80): break
            s += 7
        return r, pos
    def walk(node_off, prefix):
        pos = node_off
        termsize, pos = uleb(pos)
        if termsize:
            flags, p2 = uleb(pos)
            if flags & 0x8: # re-export
                ordv, p2 = uleb(p2)
                nend = data.index(b"\0", p2)
                name = data[p2:nend].decode("utf-8", "replace")
                if prefix: res[prefix] = ("reexp", name)
            else:
                addr, p2 = uleb(p2)
                res[prefix] = text_va + addr if addr else 0
        pos += termsize
        if pos >= len(data): return
        nchild = data[pos]; pos += 1
        for _ in range(nchild):
            end = data.index(b"\0", pos)
            label = data[pos:end].decode("utf-8", "replace")
            pos = end + 1
            child_off, pos = uleb(pos)
            walk(child_off, prefix + label)
    try:
        walk(0, "")
    except Exception as e:
        pass
    return res
