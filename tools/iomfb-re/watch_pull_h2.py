import sys
import time

sys.path.insert(0, r"D:\unixnu-build")
import deploy_split67 as d

t0 = time.time()
deadline = t0 + 3600
pulled = False
while time.time() < deadline:
    s = d.is_twrp()
    if s:
        print(f"[watch] TWRP detected ({s}), pulling logs...", flush=True)
        out = d.pull_logs(s, "alink7h2")
        print(f"[watch] pulled: {out}", flush=True)
        pulled = True
        break
    fb = [x for x in d.fb_devices() if x != "????????????"]
    if fb:
        ser = fb[0]
        print(f"[watch] fastboot detected ({ser}), rebooting to recovery...", flush=True)
        r = d.run([d.FB, "-s", ser, "reboot", "recovery"], timeout=30)
        print(f"[watch] reboot recovery rc={r.returncode} {r.stderr.strip()}", flush=True)
        time.sleep(5)
        s = d.wait_twrp(120)
        if s:
            print(f"[watch] TWRP up ({s}), pulling logs...", flush=True)
            out = d.pull_logs(s, "alink7h2")
            print(f"[watch] pulled: {out}", flush=True)
            pulled = True
            break
    time.sleep(4)

print(f"[watch] finished pulled={pulled} elapsed={time.time()-t0:.0f}s", flush=True)
sys.exit(0 if pulled else 1)
