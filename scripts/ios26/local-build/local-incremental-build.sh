#!/usr/bin/env bash
# Local incremental UniXNU iOS 26 kernel build inside WSL2 Ubuntu.
# Syncs the local (unpushed) working trees from /mnt/c into native ext4, reuses
# incremental objects + LTO reference kernel, repacks split63 with repack_boot.py.
#
# Usage (inside WSL as root, or via run-local-build.ps1 from Windows):
#   bash /mnt/c/.../local-incremental-build.sh [extra args passed to repack_boot.py, e.g. --arg foo=1]
set -euo pipefail

WS=/mnt/c/Users/Administrator/WorkBuddy/2026-12-31-01-26-52
IOS_DIR=/mnt/c/Users/Administrator/Doubao/chats/2026-12-21/new-chat-32/ios26
WIN_IOS_DIR='C:\Users\Administrator\Doubao\chats\2026-12-21\new-chat-32\ios26'
BASE_IMG="$IOS_DIR/boot_ace3v_ios26_split63.img"
FB=/mnt/c/Users/Administrator/Doubao/chats/2026-12-21/new-chat-32/tools/pt34/platform-tools/fastboot.exe
WORK="$HOME/ace3v-build"
CI_DIR="$WORK/ci"
DEV_DIR="$CI_DIR/device"

echo "=== [1/6] Sync working trees into WSL native filesystem ($WORK) ==="
mkdir -p "$CI_DIR/device"
rsync -a --delete --exclude='.git' --exclude='out/' "$WS/UniXNU-ci/" "$CI_DIR/" 2>/dev/null || {
    echo "rsync missing, installing..."
    apt-get update -qq && apt-get install -y -qq rsync
    rsync -a --delete --exclude='.git' --exclude='out/' "$WS/UniXNU-ci/" "$CI_DIR/"
}
rsync -a --delete --exclude='.git' --exclude='build/' "$WS/UniXNU-ace3v/" "$DEV_DIR/"
mkdir -p "$CI_DIR/out" "$CI_DIR/.cache"
# Persist build outputs between runs outside the rsynced source dir: symlink out subdirs to persistent dirs.
PERSIST_OUT="$HOME/ace3v-persist-out"
mkdir -p "$PERSIST_OUT/ace3v" "$PERSIST_OUT/ipsw"
for sub in ace3v ipsw; do
    if [ -L "$CI_DIR/out/$sub" ] || [ ! -e "$CI_DIR/out/$sub" ]; then
        ln -sfn "$PERSIST_OUT/$sub" "$CI_DIR/out/$sub"
    fi
done

cd "$CI_DIR"
export DEBIAN_FRONTEND=noninteractive

echo "=== [2/6] Linux cross toolchain check (/opt/unixnu-linux) ==="
PKGS=$(python3 scripts/linux/setup-toolchain.py --print-packages | tr '\n' ' ')
# shellcheck disable=SC2086
apt-get install -y -qq $PKGS git curl python3 rsync >/dev/null || true
if [ ! -x /opt/unixnu-linux/bin/clang ] && [ -z "$(ls -d /opt/unixnu-linux/* 2>/dev/null || true)" ]; then
    echo "First-time toolchain build (approx 20-40 min, happens only once)..."
    python3 scripts/linux/setup-toolchain.py -j "$(nproc)"
else
    echo "Toolchain already present in /opt/unixnu-linux (skipping build)"
fi

echo "=== [3/6] UniXNU defconfig / fetch / tree / IPSW kernelcache ==="
./unixnu defconfig ace3v_ios26_defconfig -D device
./unixnu fetch -D device
./unixnu tree -D device
./unixnu ipsw fetch -D device

TREE=$(ls -d out/ace3v/*/*/tree | head -1)
WORK_OUT=$(ls -d out/ace3v/*/* | head -1)
mkdir -p "$WORK_OUT/kernel"

# Stage GPU firmware if present in device repo (same as CI)
if [ -d "$DEV_DIR/firmware/uke-gpu" ]; then
    mkdir -p "$TREE/.cache/firmware/uke-gpu"
    cp -v "$DEV_DIR/firmware/uke-gpu/"* "$TREE/.cache/firmware/uke-gpu/" 2>/dev/null || true
fi

# Seed reviewed symbols fixture (same as CI step)
cp "$CI_DIR/ci/ios26-reviewed-symbols.json" "$TREE/kits/XnuPrelink/fixtures/fileset-ios26-23F84-symbols.json"

# Enable LTO reference reuse on archives-only changes (probe-only iterations skip LTO kernel rebuild)
python3 - "$TREE/scripts/build-fileset-release-reference.py" <<'PY'
from pathlib import Path
import sys
p = Path(sys.argv[1])
s = p.read_text()
old = """def reusable(final, record, inputs):
    try:"""
new = """def reusable(final, record, inputs):
    try:
        if os.environ.get('UNIXNU_FAST_PROBE', 'true').lower() in ('1', 'true', 'yes') and final.is_file():
            saved_fast = json.loads(record.read_text())
            left = {k: v for k, v in inputs.items() if k != 'archives'}
            right = {k: v for k, v in saved_fast['inputs'].items() if k != 'archives'}
            if left == right and saved_fast['sha256'] == file_hash(final):
                print('fast_probe: reusing LTO reference kernel (archives-only change)')
                return True"""
if old in s and 'fast_probe: reusing LTO reference kernel' not in s:
    p.write_text(s.replace(old, new, 1))
    print('Enabled fast_probe LTO reference reuse')
PY

# ld64-lto env (CI exports these before build kernel)
if [ -x /opt/unixnu-linux/ld64-lto/bin/ld ]; then
    export UNIXNU_LTO_LD=/opt/unixnu-linux/ld64-lto/bin/ld
    LIBDIR=$(llvm-config-21 --libdir 2>/dev/null || llvm-config --libdir 2>/dev/null || true)
    [ -n "$LIBDIR" ] && export LIBLTO="$(ls "$LIBDIR"/libLTO.so* 2>/dev/null | head -1)"
fi
export GITHUB_TOKEN="${GITHUB_TOKEN:-}" UNIXNU_ACEE3V_ALLOW_PREGRESSION="1" UNIXNU_FAST_PROBE="1"

echo "=== [4/6] Incremental build kernel (-j$(nproc)) ==="
time ./unixnu build kernel -D device -j "$(nproc)"

echo "=== [5/6] OSDictionary bl fix + full payload staging (entry probe + HMAC seal) + local repack ==="
# Same order as CI: OSDictionary fix on work/kernel/kernel.macho BEFORE ./unixnu build payload.
python3 "$DEV_DIR/scripts/ios26/local-build/fix_osdictionary.py" "$WORK_OUT/kernel/kernel.macho"

IPS=$(ls -d out/ipsw/23F84 | head -1)
python3 scripts/bundle-ipsw-trust.py /tmp/trustcache.bin \
    "$IPS/094-54688-107.dmg.aea.trustcache" "$IPS/094-54806-109.dmg.aea.trustcache"
truncate -s 32M /tmp/data-dummy.cdr
FIXED_SEED=$(python3 -c "import hashlib;print(hashlib.sha256(b'ace3v-ios26-fixed-chipid-v1').hexdigest()[:16])")
./unixnu build payload -D device --trust-cache /tmp/trustcache.bin \
    --data-ramdisk /tmp/data-dummy.cdr --unique-chip-id "$FIXED_SEED"

PAYLOAD_IMG=$(ls -d out/ace3v/*/*/payload/payload.img | head -1)
mkdir -p "$WS/ios26-tools/out"
LOCAL_BOOT="$WS/ios26-tools/out/boot_ace3v_ios26_local.img"
# repack_boot.py swaps in the verified seed from split63 and aligns the kernel Data UUID with it (HMAC-checked).
python3 "$DEV_DIR/scripts/ios26/repack_boot.py" --base "$BASE_IMG" \
    --payload-img "$PAYLOAD_IMG" --out "$LOCAL_BOOT" "$@"

echo "=== [6/6] Done ==="
echo "Local boot image: $LOCAL_BOOT"
echo "Boot with Windows fastboot (no partition write):"
echo "  '$FB' -s 24e82a29 boot /mnt/c${LOCAL_BOOT#/mnt/c}"

if [ "${AUTO_BOOT:-0}" = "1" ]; then
    "$FB" -s 24e82a29 devices
    "$FB" -s 24e82a29 boot "$LOCAL_BOOT"
fi
