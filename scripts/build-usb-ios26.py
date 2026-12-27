#!/usr/bin/env python3
"""Compile the iPhone 17,2 iOS 26.5.2 (23F84) USB device-mode runtime.

Binds the owned QcomDwc3Xdci subclass to the original AppleUSBXDCI of the 23F84 kernelcache
through the reviewed fixture scripts/usb-xdci-23F84.json (extracted with `ipsw kernel cpp`):
generates the opaque ABI header, checks every signed vtable entry's PAC diversity against the
original and resolves the original-address bindings. Host mode (AppleUSBXHCI) is compiled out
with QCOM_DWC3_NO_XHCI until an XHCI fixture for 23F84 exists. Emits build/usb-ios26/libUsbIos26.a
for CONFIG_XNU_EXTRA_LD_ARCHIVES.
"""
import json, os, shutil, struct, subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from kernel_target import TRIPLE

OUT = ROOT / 'build/usb-ios26'
OUT.mkdir(parents=True, exist_ok=True)
KITS = ROOT / 'kits/uke'
USB = ROOT / 'drivers/QcomDwc3'


def run(cmd, **kw):
    return subprocess.check_output([str(x) for x in cmd], timeout=300, **kw)


def require(v, why):
    if not v:
        raise SystemExit(why)


def discriminator(name):
    """clang ptrauth_string_discriminator: SipHash-2-4 with the fixed key, modulo 0xffff, plus one."""
    mask = (1 << 64) - 1
    rotl = lambda x, b: ((x << b) | (x >> (64 - b))) & mask  # noqa: E731
    key = bytes([0xb5, 0xd4, 0xc9, 0xeb, 0x79, 0x10, 0x4a, 0x79, 0x6f, 0xec, 0x8b, 0x1b, 0x42, 0x87, 0x81, 0xd4])
    k0, k1 = struct.unpack('<2Q', key)
    v = [0x736f6d6570736575 ^ k0, 0x646f72616e646f6d ^ k1, 0x6c7967656e657261 ^ k0, 0x7465646279746573 ^ k1]

    def rounds(n):
        for _ in range(n):
            v[0] = (v[0] + v[1]) & mask; v[1] = rotl(v[1], 13) ^ v[0]; v[0] = rotl(v[0], 32)
            v[2] = (v[2] + v[3]) & mask; v[3] = rotl(v[3], 16) ^ v[2]
            v[0] = (v[0] + v[3]) & mask; v[3] = rotl(v[3], 21) ^ v[0]
            v[2] = (v[2] + v[1]) & mask; v[1] = rotl(v[1], 17) ^ v[2]; v[2] = rotl(v[2], 32)
    data = name.encode()
    full = len(data) & ~7
    for i in range(0, full, 8):
        m = struct.unpack_from('<Q', data, i)[0]
        v[3] ^= m; rounds(2); v[0] ^= m
    b = len(data) << 56 & mask
    for i, c in enumerate(data[full:]):
        b |= c << (8 * i)
    v[3] ^= b; rounds(2); v[0] ^= b; v[2] ^= 0xff; rounds(4)
    return (v[0] ^ v[1] ^ v[2] ^ v[3]) % 0xffff + 1


def macho(data):
    """Load commands, segments and sections of an arm64e relocatable object."""
    magic, cpu, _, _, count = struct.unpack_from('<5I', data)
    require(magic == 0xfeedfacf and cpu == 0x100000c, 'arm64 Mach-O object')
    commands, segments, offset = [], [], 32
    for _ in range(count):
        command, size = struct.unpack_from('<2I', data, offset)
        commands.append((command, offset, size))
        if command == 0x19:
            nsects = struct.unpack_from('<I', data, offset + 64)[0]
            sections = []
            for i in range(nsects):
                at = offset + 72 + 80 * i
                va, length, fileoff = struct.unpack_from('<QQI', data, at + 32)
                sections.append({'name': data[at:at + 16].rstrip(b'\0').decode(), 'va': va, 'size': length,
                                 'fileoff': fileoff, 'command_offset': at})
            segments.append({'sections': sections})
        offset += size
    return {'commands': commands, 'segments': segments}


def object_symbols(data):
    commands = macho(data)['commands']
    st = next(p for c, p, _ in commands if c == 2)
    sy, count, strings, _ = struct.unpack_from('<4I', data, st + 8)
    found = []
    for i in range(count):
        ix, kind, _, _, va = struct.unpack_from('<IBBHQ', data, sy + i * 16)
        found.append((data[strings + ix:data.index(b'\0', strings + ix)].decode(), va, kind))
    return found


def object_vtable(data, found, name, count):
    """[(symbol, signed word)] of the first count entries of vtable name (authenticated pointer relocations)."""
    va = next(v for n, v, _ in found if n == name)
    entries = {}
    for segment in macho(data)['segments']:
        for sec in segment['sections']:
            if sec['va'] <= va < sec['va'] + sec['size']:
                ro, rc = struct.unpack_from('<2I', data, sec['command_offset'] + 56)
                for i in range(rc):
                    offset, bits = struct.unpack_from('<2I', data, ro + i * 8)
                    if bits >> 27 & 1 and bits >> 25 & 3 == 3 and bits >> 28 == 11:
                        entries[sec['va'] + offset] = (found[bits & 0xffffff][0],
                                                       struct.unpack_from('<Q', data, sec['fileoff'] + offset)[0])
    return [entries.get(va + 16 + i * 8) for i in range(count)]


def run_compile(cmd, cwd, name):
    result = subprocess.run([str(x) for x in cmd], cwd=cwd, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    (OUT / (name + '.compile.log')).write_text(result.stdout)
    if result.returncode:
        raise SystemExit(f'{name}: compile failed\n{result.stdout[-6000:]}')


sdk = run(['xcrun', '--sdk', 'iphoneos', '--show-sdk-path'], text=True).strip()
llvm = Path(os.environ.get('UNIXNU_TOOLCHAIN', '/opt/unixnu-linux')) / 'llvm/bin'
if not (llvm / 'llvm-objcopy').is_file():
    found = shutil.which('llvm-objcopy')
    llvm = Path(found).parent if found else Path(run(['brew', '--prefix', 'llvm'], text=True).strip()) / 'bin'
r = json.loads((ROOT / 'build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/iokit/DEVELOPMENT/IOPlatformExpert.cpo.json').read_text().strip().rstrip(','))


def compile_cpp(src, dst, extra=()):
    cmd, args, i = [], r['arguments'], 0
    while i < len(args):
        value = args[i]
        if value == r['file']:
            cmd.append(str(src))
        elif value == '-o':
            cmd += ['-o', str(dst)]
            i += 1
        elif value in ('-MF', '-MT', '-MJ'):
            i += 1
        elif value == '-Xclang' and args[i + 1].startswith('-W'):
            i += 1
        elif not value.startswith('-W'):
            cmd.append(value)
        i += 1
    cmd += ['-Wall', '-Wextra', '-Werror', '-Wno-unused-parameter', '-Wno-unnecessary-virtual-specifier', '-Wno-c99-designator',
            '-Wno-reorder-init-list', '-Wno-deprecated-enum-enum-conversion', '-I', str(ROOT / '.cache/xnu-work/osfmk'), *extra]
    run_compile(cmd, r['directory'], Path(dst).stem)


def compile_c(src, dst, recipe='osfmk/DEVELOPMENT/startup.o.json', extra=()):
    rc = json.loads((ROOT / 'build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837' / recipe).read_text().strip().rstrip(','))
    cmd, args, i = [], rc['arguments'], 0
    while i < len(args):
        value = args[i]
        if value == rc['file']:
            cmd.append(str(src))
        elif value in ('-o', '-MF', '-MT', '-MJ'):
            if value == '-o':
                cmd += ['-o', str(dst)]
            i += 1
        elif value == '-Xclang' and args[i + 1].startswith('-W'):
            i += 1
        elif not value.startswith('-W'):
            cmd.append(value)
        i += 1
    cmd += ['-Wall', '-Wextra', '-Werror', '-mgeneral-regs-only', '-I', str(ROOT / '.cache/xnu-work/osfmk'), '-I', str(KITS)]
    run_compile([*cmd, *extra], rc['directory'], Path(dst).stem)


# --- AppleUSBXDCI (23F84) fixture: opaque ABI header + signed vtable check ----------------
usb_abi = json.loads((ROOT / 'scripts/usb-xdci-23F84.json').read_text())
slide = int(usb_abi['collection_slide'], 16)
usb_slots = [(int(t, 16), int(d, 16)) for t, d in usb_abi['slots']]
usb_methods = {int(k): v for k, v in usb_abi['methods'].items()}
usb_names = ({int(k): v for k, v in usb_abi['macros'].items()} if 'macros' in usb_abi else
             {179: 'XDCI_KEEP_CONFIGURATIONS', 197: 'XDCI_CONNECTION_DONE', 227: 'XDCI_DESIRED_POWER',
              258: 'XDCI_UPDATE_REGISTER_FIELD',
              267: 'XDCI_TRANSPORT_ACTIVE', 268: 'XDCI_POWER_ON',
              269: 'XDCI_POWER_OFF', 270: 'XDCI_PARAMETERS', 275: 'XDCI_CONTROLLER_RESET', 277: 'XDCI_PERIODIC_USAGE',
              278: 'XDCI_PERIODIC_SET'})
# The slots that share the abstract-method stub address (the most frequent target) are declared pure.
from collections import Counter
_marker = Counter(t for t, _ in usb_slots).most_common(1)[0][0]
usb_pure = {i for i, (t, _) in enumerate(usb_slots) if t == _marker}

usb_header = '''// Generated from the reviewed AppleUSBXDCI fixture; opaque private storage only.
#pragma once
#include <IOKit/IOService.h>
'''
for slot, macro in usb_names.items():
    usb_header += f'#define {macro} {usb_methods[slot]["name"]}\n'
usb_header += f'''class AppleUSBXDCI : public IOService {{
 OSDeclareAbstractStructors(AppleUSBXDCI)
 unsigned char originalPrivate[{usb_abi['instance_size']}-sizeof(IOService)];
public:
 void free() override;
 bool init(OSDictionary *properties=nullptr) override;
 IOReturn setProperties(OSObject *) override;
 bool start(IOService *) override;
 void stop(IOService *) override;
 bool terminate(IOOptionBits options=0) override;
 IOWorkLoop *getWorkLoop() const override;
 IOReturn callPlatformFunction(const OSSymbol *,bool,void *,void *,void *,void *) override;
 IOReturn setPowerState(unsigned long,IOService *) override;
 unsigned long maxCapabilityForDomainState(IOPMPowerFlags) override;
 unsigned long initialPowerStateForDomainState(IOPMPowerFlags) override;
 IOReturn powerStateWillChangeTo(IOPMPowerFlags,unsigned long,IOService *) override;
 IOReturn powerStateDidChangeTo(IOPMPowerFlags,unsigned long,IOService *) override;
'''
for i in range(usb_abi.get('base_slots', 168), len(usb_slots)):
    m = usb_methods[i]
    suffix = '=0' if i in usb_pure else ''
    usb_header += f' virtual {m["returns"]} {m["name"]}({m["parameters"]}){suffix};\n'
usb_header += f'}};\nstatic_assert(sizeof(AppleUSBXDCI)=={usb_abi["instance_size"]},"Original controller instance size");\n'
(OUT / 'OriginalUsbXdciABI.h').write_text(usb_header)

remoteproc = ROOT / 'kits/Sm7675Platform/remoteproc'
usb_flags = ('-DQCOM_DWC3_UKE_USB2', '-DQCOM_DWC3_NO_XHCI', '-Wno-unused-function',
             '-I', str(OUT), '-I', str(USB), '-I', str(KITS),
             '-I', str(remoteproc))
compile_cpp(USB / 'QcomDwc3.cpp', OUT / 'QcomDwc3.o', usb_flags)
compile_cpp(KITS / 'UsbProbe.cpp', OUT / 'UsbProbe.o', usb_flags)
compile_cpp(KITS / 'UkeUsbBoard.cpp', OUT / 'UkeUsbBoard.o', (*usb_flags, '-I', str(ROOT / 'drivers/GopFramebuffer')))
compile_c(KITS / 'QcomRpmh.c', OUT / 'QcomRpmh.o', extra=('-I', str(KITS)))
compile_c(KITS / 'GeniI2c.c', OUT / 'GeniI2c.o', extra=('-I', str(KITS)))
# The WCD shared-SE0 I2C bus that routeWcd() needs is owned by the backlight service (AppleARMBacklight.cpp);
# compile it with its probe, as the iPadOS 27 display archive does.
compile_cpp(KITS / 'AppleARMBacklight.cpp', OUT / 'AppleARMBacklight.o', ('-Oz',))
compile_cpp(KITS / 'BacklightProbe.cpp', OUT / 'BacklightProbe.o', usb_flags)
# The display backend is not part of the iOS 26 USB-only archive: stub its two entry points and
# the boot-log statistics array the USB probe fills.
usb_stubs = OUT / 'UsbIos26Stubs.cpp'
usb_stubs.write_text('''// SPDX-License-Identifier: BSD-2-Clause-Patent
// Generated by build-usb-ios26.py: display hooks and boot-log counters for the USB-only build.
#include "NativeExternalDisplay.h"
#include "UkeUsbBoard.h"
extern "C" __attribute__((weak)) bool native_legacy_dp_debug() { return false; }
extern "C" __attribute__((weak)) bool native_legacy_panel_dma_left_ready() { return false; }
extern "C" __attribute__((weak)) IOReturn native_legacy_panel_route_dma(bool) { return kIOReturnUnsupported; }
__attribute__((weak)) IOReturn uke_dp_set_external_display(const NativeExternalDisplayLink *) { return kIOReturnUnsupported; }
''')
compile_cpp(usb_stubs, OUT / 'UsbIos26Stubs.o', usb_flags)

usb_raw = (OUT / 'QcomDwc3.o').read_bytes()
usb_found = object_symbols(usb_raw)
usb_bindings = {n: int(v, 16) + slide for n, v in usb_abi['bindings'].items()}
usb_vt = '__ZTV12QcomDwc3Xdci'
usb_entries = object_vtable(usb_raw, usb_found, usb_vt, len(usb_slots))
require(all(usb_entries), f'{usb_vt}: at least the {len(usb_slots)} AppleUSBXDCI entries')
for i, (name, word) in enumerate(usb_entries):
    require(word >> 63 and word >> 48 & 1 and word >> 49 & 3 == 0 and (word >> 32) & 0xffff == usb_slots[i][1],
            f'{usb_vt} slot {i} ({name}) signed with the original diversity {usb_slots[i][1]:#x}')
    if '12AppleUSBXDCI' in name:
        require(i not in usb_pure, f'{usb_vt} slot {i} ({name}) implements an abstract original slot')
        require(usb_bindings.setdefault(name, usb_slots[i][0] + slide) == usb_slots[i][0] + slide, f'{name}: one original address')
    elif not name.startswith(('__ZN12QcomDwc3Xdci', '__ZNK12QcomDwc3Xdci')):
        require(i < usb_abi.get('base_slots', 168), f'{usb_vt} slot {i} ({name}) is inherited from IOService')
usb_slot_by_diversity = {d: i for i, (_, d) in enumerate(usb_slots)}
for name in sorted({n for n, _, k in usb_found if k == 1 and '12AppleUSBXDCI' in n} - set(usb_bindings)):
    slot = usb_slot_by_diversity.get(discriminator(name[1:]))
    require(slot is not None and slot not in usb_pure, f'{name}: an original concrete AppleUSBXDCI slot')
    usb_bindings[name] = usb_slots[slot][0] + slide

USB_DATA = {'__ZN12AppleUSBXDCI10gMetaClassE', '__ZTV12AppleUSBXDCI'}
usb_text, usb_addresses = '.text\n.p2align 2\n', ''
for name, va in sorted(usb_bindings.items()):
    if name in USB_DATA:
        usb_addresses += f'.globl {name}\n.set {name}, {va:#x}\n'
    else:
        usb_addresses += f'.globl {name}.original\n.set {name}.original, {va:#x}\n'
        usb_text += f'.globl {name}\n{name}:\n bti c\n b {name}.original\n'
(OUT / 'usb-bindings.S').write_text(usb_text)
(OUT / 'usb-addresses.S').write_text(usb_addresses)
for stem in ('usb-bindings', 'usb-addresses'):
    run(['xcrun', 'clang', '-target', TRIPLE, '-isysroot', sdk, '-c', OUT / (stem + '.S'), '-o', OUT / (stem + '.o')])

usb_late = OUT / 'QcomDwc3.late.o'
run([llvm / 'llvm-objcopy', '--remove-section=__DATA,__mod_init_func', '--globalize-symbol=__GLOBAL__sub_I_QcomDwc3.cpp',
     OUT / 'QcomDwc3.o', usb_late])
backlight_late = OUT / 'AppleARMBacklight.late.o'
run([llvm / 'llvm-objcopy', '--remove-section=__DATA,__mod_init_func', '--globalize-symbol=__GLOBAL__sub_I_AppleARMBacklight.cpp',
     OUT / 'AppleARMBacklight.o', backlight_late])

archive = OUT / 'libUsbIos26.a'
archive.unlink(missing_ok=True)
objects = [usb_late, backlight_late, OUT / 'BacklightProbe.o', OUT / 'usb-bindings.o', OUT / 'usb-addresses.o', OUT / 'UsbProbe.o', OUT / 'UkeUsbBoard.o', OUT / 'QcomRpmh.o', OUT / 'GeniI2c.o', OUT / 'UsbIos26Stubs.o']
subprocess.run(['xcrun', 'ar', 'rcs', str(archive), *map(str, objects)], check=True)
print(f'usb-ios26: {archive}')
