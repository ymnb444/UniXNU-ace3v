#!/usr/bin/env python3
"""Compile the minimal iOS26 kernel boot support objects (UkeBootStages + sleep-ready stub).

The full display/GPU archive builder binds iPadOS 27 24A446 original-class ABI fixtures; the
iPhone 17,2 iOS 26 first-boot kernel only needs the boot-stage framebuffer checkpoint hooks and
the weak sleep interlock symbol. This script compiles those unchanged package sources with the
same arm64e compile recipe as the rest of the kernel and emits a force-loaded archive.
"""
import json, subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'build/ios26-boot-stubs'
OUT.mkdir(parents=True, exist_ok=True)
recipe = json.loads((ROOT / 'build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/iokit/DEVELOPMENT/IOPlatformExpert.cpo.json').read_text().strip().rstrip(','))

def compile_cpp(src, dst, extra=()):
    cmd, args, i = [], recipe['arguments'], 0
    while i < len(args):
        v = args[i]
        if v == recipe['file']:
            cmd.append(str(src))
        elif v == '-o':
            cmd += ['-o', str(dst)]; i += 1
        elif v in ('-MF', '-MT', '-MJ'):
            i += 1
        elif v == '-Xclang' and args[i + 1].startswith('-W'):
            i += 1
        elif not v.startswith('-W'):
            cmd.append(v)
        i += 1
    cmd += ['-Wall', '-Wextra', '-Werror', '-Wno-unused-parameter',
            '-Wno-unnecessary-virtual-specifier', '-Wno-c99-designator',
            '-Wno-reorder-init-list', '-Wno-deprecated-enum-enum-conversion',
            '-I', str(ROOT / '.cache/xnu-work/osfmk'), *extra]
    r = subprocess.run([str(x) for x in cmd], cwd=recipe['directory'], text=True,
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    (OUT / (Path(dst).stem + '.compile.log')).write_text(r.stdout)
    if r.returncode:
        raise SystemExit(f'{src}: compile failed\n{r.stdout[-4000:]}')

stage = ROOT / 'kits/uke/UkeBootStages.cpp'
compile_cpp(stage, OUT / 'UkeBootStages.o', ('-I', str(ROOT / 'scripts')))
stub = OUT / 'ios26_sleep_stub.cpp'
stub.write_text('''
extern "C" bool uke_platform_sleep_ready(void) { return false; }
extern "C" void uke_sleep_probe(void) {}
''')
compile_cpp(stub, OUT / 'ios26_sleep_stub.o')
archive = OUT / 'libIos26BootStubs.a'
archive.unlink(missing_ok=True)
subprocess.run(['xcrun', 'ar', 'rcs', str(archive), str(OUT / 'UkeBootStages.o'), str(OUT / 'ios26_sleep_stub.o')], check=True)
print(f'ios26-boot-stubs: {archive}')
