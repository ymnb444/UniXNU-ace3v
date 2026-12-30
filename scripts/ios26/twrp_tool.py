#!/usr/bin/env python3
"""One-command TWRP log tool for Ace 3V UniXNU iOS 26 (no full-userdata tail, no manual offsets).

Subcommands:
  enter           Flash twrp_ace3v.img to recovery partition and reboot into TWRP (boot stays untouched).
  pull            (Phone already in TWRP) Pull last 32 MiB of userdata via dd, decode & filter.
  enter-pull      enter + pull in one shot (phone must start in bootloader fastboot).
  restore         Restore stock ColorOS 17 recovery.img back to the recovery partition.

Safety:
  - Never touches userdata content (reads ONLY the trailing 32 MiB log window).
  - Never runs fastboot -w or format.
  - Verifies recovery partition size before flashing.
"""
import argparse
import datetime as dt
import re
import subprocess
import sys
import time
from pathlib import Path

PT_DIR = Path(r"C:\Users\Administrator\WorkBuddy\2026-12-31-01-26-52\assets\tools\pt34\platform-tools")
FB = str(PT_DIR / "fastboot.exe")
ADB = str(PT_DIR / "adb.exe")
BASE_DIR = Path(r"C:\Users\Administrator\WorkBuddy\2026-12-31-01-26-52\assets")
TWRP_IMG = BASE_DIR / "ios26" / "twrp_ace3v.img"
STOCK_RECOVERY = BASE_DIR / "cos17" / "images" / "recovery.img"
DECODER = Path(r"C:\Users\Administrator\WorkBuddy\2026-12-31-01-26-52\UniXNU-ace3v\tools\decode-ukelog.py")
OUT_DIR = Path(__file__).resolve().parent / "logs"
BLOCK = 4096
WINDOW = 8192 * BLOCK  # 32 MiB

DEFAULT_PAT = re.compile(
    r'NativeRamBlock|RamBlock|UkeLastLog|UKE PANIC|UKE TH|UKE CPU|UKE PROCS|UKE UNMAPPED|'
    r'panic|Panic|mount failed|overlay open|persistent store|refused|scratch Data|root manifest|ShengUfs|NativeUfs'
)


def sh(cmd, timeout=120, check=True):
    r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, timeout=timeout)
    if check and r.returncode != 0:
        raise RuntimeError(f"Command failed ({r.returncode}): {' '.join(str(c) for c in cmd)}\n{r.stdout}\n{r.stderr}")
    return r


def fb_vars():
    out = {}
    r = sh([FB, 'getvar', 'all'], timeout=30, check=False)
    for ln in (r.stderr + '\n' + r.stdout).splitlines():
        m = re.match(r'\(bootloader\)\s*([^:]+):\s*(.*)', ln.strip())
        if m:
            out[m.group(1).strip()] = m.group(2).strip()
    return out


def ensure_bootloader_fastboot():
    r = sh([FB, 'devices'], check=False)
    devs = [l for l in r.stdout.splitlines() if l.strip().endswith('fastboot')]
    if not devs:
        raise SystemExit('No fastboot device found. Connect phone in Fastboot Mode first.')
    v = fb_vars()
    if v.get('is-userspace') == 'yes':
        print('Device is in fastbootd (userspace fastboot). Rebooting to bootloader fastboot...')
        sh([FB, 'reboot', 'bootloader'])
        time.sleep(5)
        for _ in range(30):
            if fb_vars().get('is-userspace') == 'no':
                break
            time.sleep(2)
        v = fb_vars()
        if v.get('is-userspace') != 'no':
            raise SystemExit('Could not reach bootloader fastboot.')
    return v


def flash_recovery_and_boot(image: Path):
    v = ensure_bootloader_fastboot()
    sz_hex = v.get('partition-size:recovery') or v.get('partition-size:recovery_' + v.get('current-slot', 'b'))
    if sz_hex:
        part_size = int(sz_hex, 16) if sz_hex.startswith('0x') else int(sz_hex)
        if image.stat().st_size > part_size:
            raise SystemExit(f'{image.name} ({image.stat().st_size}) larger than recovery partition ({part_size})!')
        print(f'recovery partition size = {part_size:,} bytes, image = {image.stat().st_size:,} bytes (OK)')
    else:
        print('Warning: partition-size:recovery not reported; continuing with standard recovery target.')
    slot = v.get('current-slot', '')
    target = 'recovery_' + slot if slot in ('a', 'b') else 'recovery'
    print(f'Flashing {image} -> {target} ...')
    sh([FB, 'flash', target, image], timeout=120)
    print('Rebooting into recovery...')
    sh([FB, 'reboot', 'recovery'], timeout=30)


def wait_adb(timeout_s=90):
    deadline = time.time() + timeout_s
    restarted = False
    while time.time() < deadline:
        r = subprocess.run([ADB, 'devices'], capture_output=True, text=True)
        lines = [l for l in r.stdout.splitlines()[1:] if l.strip()]
        if any('\tdevice' in l for l in lines):
            return True
        if not restarted and time.time() < deadline - timeout_s + 25:
            subprocess.run([ADB, 'kill-server'], capture_output=True)
            subprocess.run([ADB, 'start-server'], capture_output=True)
            restarted = True
        time.sleep(3)
    return False


def check_twrp_shell():
    r = subprocess.run([ADB, 'shell', 'getprop ro.twrp.version; id'], capture_output=True, text=True, timeout=15)
    info = (r.stdout + ' ' + r.stderr).strip()
    print('Recovery probe:', info.replace('\n', ' | '))
    r2 = subprocess.run([ADB, 'shell', 'ls -l /dev/block/by-name/userdata'], capture_output=True, text=True, timeout=15)
    if r2.returncode != 0:
        raise SystemExit(f'Cannot access /dev/block/by-name/userdata in recovery: {r2.stderr or r2.stdout}')
    return info


def pull_logs(all_records=False):
    if not wait_adb(30):
        raise SystemExit('adb device not found in recovery (run enter-pull from fastboot, or check USB).')
    check_twrp_shell()

    r = sh([ADB, 'shell', 'blockdev --getsz /dev/block/by-name/userdata'])
    sectors = int(re.search(r'\d+', r.stdout).group())
    total_bytes = sectors * 512
    skip = (total_bytes - WINDOW) // BLOCK
    print(f'userdata = {total_bytes:,} bytes ({total_bytes/1024**3:.2f} GiB), reading last 32 MiB at 4K-block skip={skip}')

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now().strftime('%Y%m%d-%H%M%S')
    raw_path = OUT_DIR / f'ukelog-{stamp}.bin'
    txt_path = OUT_DIR / f'ukelog-{stamp}.txt'
    unique_path = OUT_DIR / f'ukelog-{stamp}-unique.txt'

    dd_cmd = f'dd if=/dev/block/by-name/userdata bs=4096 skip={skip} count=8192 2>/dev/null'
    t0 = time.time()
    with raw_path.open('wb') as f:
        p = subprocess.run([ADB, 'exec-out', dd_cmd], stdout=f)
    dt_pull = time.time() - t0
    if p.returncode != 0 or raw_path.stat().st_size != WINDOW:
        raise SystemExit(f'dd pull size mismatch: got {raw_path.stat().st_size}, expected {WINDOW}')
    print(f'Pulled 32 MiB in {dt_pull:.1f}s -> {raw_path}')

    cmd = [sys.executable, str(DECODER), str(raw_path), '-o', str(txt_path)] + (['--all'] if all_records else [])
    r = subprocess.run(cmd, capture_output=True, text=True)
    print(r.stdout.strip(), r.stderr.strip())
    if r.returncode != 0:
        raise SystemExit('decode-ukelog.py failed (ring empty or this boot never wrote records).')

    # Consecutive-dedup + global dedup view for quick reading (keep seq and unique stream)
    raw_lines = txt_path.read_text(encoding='utf-8', errors='replace').splitlines()
    seen = set()
    uniq = []
    for ln in raw_lines:
        # strip trailing spaces only; keep exact line content for dedup
        key = ln.rstrip()
        if key not in seen:
            seen.add(key)
            uniq.append(ln)
    unique_path.write_text('\n'.join(uniq) + '\n', encoding='utf-8')

    hits = [l for l in uniq if DEFAULT_PAT.search(l)]
    print(f'\n=== Key lines ({len(hits)} matched of {len(uniq)} unique lines) ===')
    for l in hits[-120:]:
        print(l)
    print(f'\nFull decoded log : {txt_path}')
    print(f'Unique-dedup log : {unique_path}')


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('cmd', choices=['enter', 'pull', 'enter-pull', 'restore'])
    ap.add_argument('--all', action='store_true', help='decode all records in ring instead of newest contiguous run')
    args = ap.parse_args()

    if args.cmd == 'enter':
        flash_recovery_and_boot(TWRP_IMG)
        if wait_adb(60):
            print('TWRP adb is up.')
        else:
            print('TWRP not enumerated on adb yet. If phone shows stock recovery or Android, check boot partition.')
    elif args.cmd == 'enter-pull':
        flash_recovery_and_boot(TWRP_IMG)
        if not wait_adb(75):
            raise SystemExit('TWRP adb did not come up within 75s. Check phone screen.')
        time.sleep(3)
        pull_logs(args.all)
    elif args.cmd == 'pull':
        pull_logs(args.all)
    elif args.cmd == 'restore':
        flash_recovery_and_boot(STOCK_RECOVERY)
        print('Stock ColorOS recovery restored. Rebooted into recovery (hold power or use fastboot boot next).')


if __name__ == '__main__':
    main()
