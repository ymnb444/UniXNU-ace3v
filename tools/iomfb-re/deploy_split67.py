import os
import datetime as dt
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, r"D:\unixnu-build")

BASE = Path(r"C:\Users\Administrator\WorkBuddy\2026-12-31-01-26-52")
FB = str(BASE / "assets/platform-tools/fastboot.exe")
ADB = str(BASE / "assets/platform-tools/adb.exe")
TWRP = str(BASE / "assets/twrp_ace3v.img")
DECODER = str(BASE / "UniXNU-ace3v/tools/decode-ukelog.py")
SERIAL = "24e82a29"
IMG = Path(os.environ.get("SPLIT_IMG", r"D:\unixnu-build\out\boot_ace3v_ios26_split67.img"))
OUTDIR = Path(r"D:\unixnu-build\logs")
OUTDIR.mkdir(parents=True, exist_ok=True)

OBSERVE_SECS = float(sys.argv[1]) if len(sys.argv) > 1 else 200.0


def run(cmd, timeout=30):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, 124, "", "timeout")


def fb_devices():
    r = run([FB, "devices"], timeout=10)
    out = []
    for ln in (r.stdout or "").splitlines():
        if ln.strip().endswith("fastboot"):
            out.append(ln.split()[0])
    return out


def adb_states():
    r = run([ADB, "devices"], timeout=10)
    out = {}
    for ln in (r.stdout or "").splitlines()[1:]:
        parts = ln.split()
        if len(parts) >= 2:
            out[parts[0]] = parts[1]
    return out


def is_twrp(serial=None):
    st = adb_states()
    cand = [serial] if serial else list(st.keys())
    for s in cand:
        if st.get(s) not in ("recovery", "device"):
            continue
        r = run([ADB, "-s", s, "shell", "getprop ro.twrp.version"], timeout=10)
        if (r.stdout or "").strip():
            return s
        # fallback: recovery mode with /sbin/adbd + sda14 accessible and not iOS
        r2 = run([ADB, "-s", s, "shell", "uname -s; ls /sbin/recovery"], timeout=10)
        if "Darwin" not in (r2.stdout or "") and "/sbin/recovery" in (r2.stdout or ""):
            return s
    return None


def wait_fastboot(timeout_s):
    t0 = time.time()
    while time.time() - t0 < timeout_s:
        ds = fb_devices()
        if ds:
            return ds[0]
        time.sleep(2)
    return None


def wait_twrp(timeout_s):
    t0 = time.time()
    while time.time() - t0 < timeout_s:
        s = is_twrp()
        if s:
            return s
        time.sleep(3)
    return None


def pull_logs(serial, tag):
    time.sleep(3)
    r = run([ADB, "-s", serial, "shell", "cat /sys/block/sda/sda14/size"], timeout=20)
    m = re.search(r"\d+", r.stdout or "")
    if not m:
        r = run([ADB, "-s", serial, "shell", "blockdev --getsz /dev/block/by-name/userdata"], timeout=20)
        m = re.search(r"\d+", r.stdout or "")
    if not m:
        raise RuntimeError(f"cannot read userdata sectors: {r.stdout} {r.stderr}")
    sectors = int(m.group())
    skip = sectors // 8 - 8192
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    raw = OUTDIR / f"ukelog-{tag}-{stamp}.bin"
    txt_last = OUTDIR / f"ukelog-{tag}-{stamp}-last.txt"
    txt_all = OUTDIR / f"ukelog-{tag}-{stamp}-all.txt"
    dd = f"dd if=/dev/block/sda14 bs=4096 skip={skip} count=8192 2>/dev/null"
    print(f"[pull] pulling 32 MiB from userdata (skip={skip}) -> {raw}", flush=True)
    with raw.open("wb") as f:
        p = subprocess.run([ADB, "-s", serial, "exec-out", dd], stdout=f, timeout=180)
    if raw.stat().st_size != 8192 * 4096:
        raise RuntimeError(f"bad dump size {raw.stat().st_size} rc={p.returncode}")
    run([sys.executable, DECODER, str(raw), "-o", str(txt_last)], timeout=120)
    run([sys.executable, DECODER, str(raw), "--all", "-o", str(txt_all)], timeout=120)
    print(f"[pull] decoded -> {txt_last}\n[pull]           {txt_all}", flush=True)
    return txt_last, txt_all, stamp


def enter_twrp_from_fastboot(serial):
    r = run([FB, "-s", serial, "getvar", "current-slot"], timeout=15)
    m = re.search(r"current-slot:\s*(\S+)", (r.stdout or "") + (r.stderr or ""))
    slot = m.group(1) if m else "b"
    print(f"[twrp] current-slot={slot}", flush=True)
    if slot == "b":
        rr = run([FB, "-s", serial, "reboot", "recovery"], timeout=30)
        print(f"[twrp] fastboot reboot recovery rc={rr.returncode} {rr.stderr.strip()}", flush=True)
        s = wait_twrp(150)
        if s:
            return s
    print("[twrp] booting TWRP image via fastboot boot...", flush=True)
    rr = run([FB, "-s", serial, "boot", TWRP], timeout=60)
    print(f"[twrp] fastboot boot twrp rc={rr.returncode} {rr.stderr.strip()}", flush=True)
    s = wait_twrp(180)
    if s:
        return s
    raise RuntimeError("could not reach TWRP adb from fastboot")


def main():
    assert IMG.is_file(), f"missing image {IMG}"
    import json
    meta_p = Path(r"D:\unixnu-build\out\split67-meta.json")
    meta = json.loads(meta_p.read_text(encoding="utf-8")) if meta_p.exists() else {}
    head = subprocess.run(["git", "-C", str(BASE / "UniXNU-ace3v"), "rev-parse", "--short", "HEAD"], capture_output=True, text=True).stdout.strip()
    if not os.environ.get("SPLIT_IMG") and meta.get("device_commit") != head:
        raise SystemExit(f"[deploy] refusing stale image: meta commit={meta.get('device_commit')} expected HEAD={head}")
    print(f"[deploy] image={IMG} size={IMG.stat().st_size} verified commit={meta.get('device_commit')}", flush=True)

    fb_serial = fb_devices()[0] if fb_devices() else None
    if not fb_serial:
        st = adb_states()
        print(f"[deploy] current adb states={st}; rebooting to bootloader...", flush=True)
        for s, mode in st.items():
            if mode in ("recovery", "device", "sideload"):
                run([ADB, "-s", s, "reboot", "bootloader"], timeout=20)
        fb_serial = wait_fastboot(120)
        if not fb_serial:
            print("[deploy] Phone not in fastboot (likely on panic screen). Please force into fastboot now (Power+VolDown / Power+VolUp); waiting up to 15min...", flush=True)
            fb_serial = wait_fastboot(900)
        if not fb_serial:
            raise SystemExit("[deploy] no fastboot device")
    print(f"[deploy] fastboot serial={fb_serial}", flush=True)
    time.sleep(1)
    r = run([FB, "-s", fb_serial, "boot", str(IMG)], timeout=90)
    print(f"[deploy] fastboot boot split67 rc={r.returncode}\n{r.stdout}{r.stderr}", flush=True)
    if r.returncode != 0:
        raise SystemExit("[deploy] fastboot boot failed")

    boot_t0 = time.time()
    print(f"[deploy] split67 booted. Observing for {OBSERVE_SECS:.0f}s (please watch phone screen for SpringBoard / UKE67 HUD).", flush=True)
    last_sig = None
    while time.time() - boot_t0 < OBSERVE_SECS:
        st = adb_states()
        fb = fb_devices()
        sig = f"adb={st} fastboot={fb}"
        if sig != last_sig:
            print(f"[obs {time.time()-boot_t0:.0f}s] {sig}", flush=True)
            last_sig = sig
        # If XNU adbd exposes root shell early, report but keep collecting probes.
        time.sleep(5)

    print("[deploy] observation window over; trying automatic reboot to recovery...", flush=True)
    s = wait_twrp(5)
    if not s:
        # Try standard adb reboot recovery on any non-offline device
        st = adb_states()
        for ser, mode in st.items():
            if mode in ("device", "recovery"):
                print(f"[deploy] trying adb -s {ser} reboot recovery (state={mode})", flush=True)
                run([ADB, "-s", ser, "reboot", "recovery"], timeout=15)
                time.sleep(3)
                run([ADB, "-s", ser, "shell", "reboot", "recovery"], timeout=10)
        s = wait_twrp(35)

    if not s:
        print("[ACTION NEEDED] Phone did not reboot itself to TWRP. Please hold Power+VolUp to force fastboot (or force-restart and enter fastboot). Auto-handoff will trigger the moment fastboot appears (15 min window).", flush=True)
        ser_fb = wait_fastboot(900)
        if not ser_fb:
            raise SystemExit("[deploy] timed out waiting for manual fastboot")
        print(f"[deploy] fastboot detected ({ser_fb}); entering TWRP automatically...", flush=True)
        time.sleep(2)
        s = enter_twrp_from_fastboot(ser_fb)
    else:
        print(f"[deploy] phone is in TWRP ({s}) without manual intervention", flush=True)

    txt_last, txt_all, stamp = pull_logs(s, "split67")
    sym_out = OUTDIR / f"split67-symbolized-{stamp}.txt"
    with sym_out.open("w", encoding="utf-8") as f:
        p = subprocess.run([sys.executable, r"D:\unixnu-build\symbolize_uke_bt.py", str(txt_last)] + ([os.environ["SPLIT_KMACHO"]] if os.environ.get("SPLIT_KMACHO") else []), stdout=f, stderr=subprocess.STDOUT, text=True)
    print(f"[symbolize] rc={p.returncode} -> {sym_out}", flush=True)

    text = txt_last.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    print(f"[summary] txt_last lines={len(lines)}", flush=True)
    keys = ("split67 GOP scanout", "CPU frame done", "finishTransfer", "panic", "Panic", "vsync hz=")
    hits = [l for l in lines if any(k in l for k in keys)]
    for l in hits[:12] + ["..."] + hits[-20:]:
        print("  ", l[:240], flush=True)
    # Latest SEL/TL/NPORT snapshot
    idx_tl = max((i for i, l in enumerate(lines) if "UKE TL" in l), default=-1)
    if idx_tl >= 0:
        print("=== latest NPORT/TL snapshot ===", flush=True)
        tl_lines = [l for l in lines[idx_tl:idx_tl + 400] if any(k in l for k in ("UKE TL", "UKE NPORT", "UKE VT", "UKE DISP state", "UKE DISP vsync"))]
        for l in tl_lines[-30:]:
            print("  ", l[:240], flush=True)
    print(f"SYMBOLIZED_FILE: {sym_out}", flush=True)
    print(f"SPLIT67_PULL_DONE phone_in_twrp={is_twrp(s)}", flush=True)


if __name__ == "__main__":
    main()
