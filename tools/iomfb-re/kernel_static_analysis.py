#!/usr/bin/env python3
"""Static analysis helper for the Ace 3V iOS 26.5.2 (23F84) kernel used in alink7*.
Kernel Mach-O (offline copy): D:/unixnu-build/out/alink7fix-kernel.macho
Important: __DATA_CONST vtable / IOExternalMethodDispatch entries are chained fixups:
    fn_unslid_va = KERNEL_BASE + (entry & 0xffffffff)
where KERNEL_BASE = __TEXT vmaddr = 0xfffffff007004000.
Auth discriminators are in bits 32..47 (e.g. 0xa59b matches movk x16, #0xa59b, lsl #48).
"""
import struct
import sys
from capstone import Cs, CS_ARCH_ARM64, CS_MODE_ARM

KERNEL_MACHO = r"D:/unixnu-build/out/alink7fix-kernel.macho"
md = Cs(CS_ARCH_ARM64, CS_MODE_ARM)
md.skipdata = True


class KernelImage:
    def __init__(self, path=KERNEL_MACHO):
        self.k = open(path, "rb").read()
        self.segs = {}
        ncmds = struct.unpack_from("<I", self.k, 16)[0]
        p = 32
        for _ in range(ncmds):
            cmd, cmdsize = struct.unpack_from("<II", self.k, p)
            if cmd == 0x19:
                name = self.k[p + 8:p + 24].rstrip(b"\0").decode()
                va, vs, fo, fs = struct.unpack_from("<QQQQ", self.k, p + 24)
                self.segs[name] = (va, vs, fo, fs)
            p += cmdsize
        self.base = self.segs["__TEXT"][0]

    def rd(self, va, n):
        for name, (vm, vs, fo, fs) in self.segs.items():
            if vm <= va and va + n <= vm + fs:
                return self.k[fo + (va - vm):fo + (va - vm) + n]
        return b""

    def u64(self, va):
        b = self.rd(va, 8)
        return struct.unpack("<Q", b)[0] if len(b) == 8 else 0

    def fixup_fn(self, entry):
        return self.base + (entry & 0xffffffff)

    def disasm(self, va, n):
        return list(md.disasm(self.rd(va, n), va))

    def resolve_b(self, va, max_hops=8):
        for _ in range(max_hops):
            insns = self.disasm(va, 0x20)
            moved = False
            for ins in insns:
                if ins.mnemonic in ("bti", "nop"):
                    continue
                if ins.mnemonic == "b":
                    va = int(ins.op_str.lstrip("#"), 16)
                    moved = True
                break
            if not moved:
                break
        return va

    def vtable_slot(self, vt_va, slot_off):
        entry = self.u64(vt_va + slot_off)
        fn = self.fixup_fn(entry)
        return entry, fn, self.resolve_b(fn)

    def dispatch_table(self, tab_va=0xfffffff0081302f0, count=94, stride=0x18):
        rows = []
        for i in range(count):
            va = tab_va + i * stride
            q0, q1, q2 = self.u64(va), self.u64(va + 8), self.u64(va + 16)
            fn = self.fixup_fn(q0)
            rows.append((i, fn, q1, q2))
        return rows


if __name__ == "__main__":
    k = KernelImage()
    print("__TEXT base:", hex(k.base), "segments:", list(k.segs))
    if len(sys.argv) >= 4 and sys.argv[1] == "vt":
        vt = int(sys.argv[2], 16)
        for off_s in sys.argv[3:]:
            off = int(off_s, 16)
            e, fn, real = k.vtable_slot(vt, off)
            print(f"vt+{off:#x}: entry={e:#x} fn={fn:#x} resolved_b={real:#x} disc={(e>>32)&0xffff:#x}")
    elif len(sys.argv) >= 2 and sys.argv[1] == "dispatch":
        for i, fn, q1, q2 in k.dispatch_table():
            print(f"sel {i}: fn={fn:#x} scalarIn={q1 & 0xffffffff} structIn={(q1 >> 32) & 0xffffffff} q2={q2:#x}")
    elif len(sys.argv) >= 3 and sys.argv[1] == "dis":
        va, n = int(sys.argv[2], 16), int(sys.argv[3], 0)
        for ins in k.disasm(va, n):
            print(f"{ins.address:#x}: {ins.mnemonic} {ins.op_str}")
