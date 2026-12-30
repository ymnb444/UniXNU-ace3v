#!/usr/bin/env python3
"""Headless end-to-end CI build & deploy helper for agent / non-interactive use.

Assumes GitHub credentials are already cached in GCM (one interactive login done).
Steps:
  1. git push local commits (UniXNU-ace3v and/or UniXNU-ci) using system/local proxy.
  2. dispatch ace3v-kernel-ios26.yml (fast_probe=True by default) on UniXNU-ci.
  3. poll run + current job step until completed.
  4. on failure: download failed job logs to --out-dir for immediate inspection.
     on success: download artifact zip and run repack_boot.py (--ci-artifact, auto seed+UUID+HMAC).
  5. with --boot: run pt34 fastboot boot if phone is in fastboot (never flashes partitions).
"""
import argparse
import datetime as dt
import glob
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

CI_REPO_API = "https://api.github.com/repos/ymnb444/UniXNU-ci"
WORKFLOW = "ace3v-kernel-ios26.yml"
DEFAULT_BASE = Path(r"C:\Users\Administrator\WorkBuddy\2026-12-31-01-26-52\assets\ios26\boot_ace3v_ios26_split63.img")
DEFAULT_FASTBOOT = Path(r"C:\Users\Administrator\WorkBuddy\2026-12-31-01-26-52\assets\tools\pt34\platform-tools\fastboot.exe")


def find_git():
    exe = shutil.which("git")
    if exe and os.path.exists(exe):
        git_bin = Path(exe).resolve().parent
        pg_root = git_bin.parent if git_bin.name.lower() in ("cmd", "bin") else git_bin
        cmd_dir = pg_root / "cmd"
        mingw_bin = pg_root / "mingw64" / "bin"
        cmd_dir = str(cmd_dir) if cmd_dir.is_dir() else str(git_bin)
        mingw_bin = str(mingw_bin) if mingw_bin.is_dir() else str(git_bin)
        sep = ";" if os.name == "nt" else ":"
        os.environ["PATH"] = cmd_dir + sep + mingw_bin + sep + os.environ.get("PATH", "")
        return str(cmd_dir + ("\\git.exe" if os.name == "nt" else "/git"))
    pattern = os.path.expandvars(r"%LOCALAPPDATA%\Programs\WorkBuddy\versions\*\resources\vendor\PortableGit\cmd\git.exe")
    hits = sorted(glob.glob(pattern), reverse=True)
    if hits:
        cmd_dir = Path(hits[0]).parent
        mingw_bin = cmd_dir.parent / "mingw64" / "bin"
        sep = ";" if os.name == "nt" else ":"
        os.environ["PATH"] = str(cmd_dir) + sep + str(mingw_bin) + sep + os.environ.get("PATH", "")
        return hits[0]
    raise SystemExit("git.exe not found")


def find_proxy(explicit=""):
    if explicit:
        return explicit if "://" in explicit else f"http://{explicit}"
    if os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy"):
        return ""  # caller env already configured
    try:
        import winreg
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Internet Settings")
        enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
        server, _ = winreg.QueryValueEx(key, "ProxyServer")
        winreg.CloseKey(key)
        if enabled and server:
            s = str(server)
            if "https=" in s:
                addr = s.split("https=")[1].split(";")[0]
            elif "http=" in s:
                addr = s.split("http=")[1].split(";")[0]
            else:
                addr = s
            return addr if addr.startswith("http") else f"http://{addr}"
    except Exception:
        pass
    return ""


def run_git(git, cwd, args, env):
    r = subprocess.run([git] + args, cwd=str(cwd), env=env, capture_output=True, text=True, timeout=300)
    if r.returncode != 0:
        raise SystemExit(f"git {' '.join(args)} failed in {cwd}:\n{r.stdout}\n{r.stderr}")
    return r.stdout.strip()


def get_token(git, env):
    e = dict(env, GCM_INTERACTIVE="Never", GIT_TERMINAL_PROMPT="0")
    r = subprocess.run([git, "credential", "fill"], input="protocol=https\nhost=github.com\n\n",
                       capture_output=True, text=True, timeout=30, env=e)
    for line in r.stdout.splitlines():
        if line.startswith("password="):
            return line[len("password="):].strip()
    raise SystemExit("No cached GitHub token in GCM; run one interactive 'git push' first.")


class GitHubAPI:
    def __init__(self, token, proxy):
        self.token = token
        self.proxy = proxy
        handlers = []
        if proxy:
            handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
        else:
            # Explicitly bypass caller proxy env if proxy=="" and caller wants direct:
            pass
        self.opener = urllib.request.build_opener(*handlers)

    def req(self, method, url, body=None, raw=False):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers={
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            **({"Content-Type": "application/json"} if data else {}),
        })
        with self.opener.open(req, timeout=120) as resp:
            return resp.read() if raw else (json.loads(resp.read().decode() or "{}") or {})


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--workspace", type=Path, default=Path(__file__).resolve().parents[3])
    ap.add_argument("--full-build", action="store_true", help="fast_probe=False (rebuild LTO ref + auto-inventory)")
    ap.add_argument("--skip-push", action="store_true")
    ap.add_argument("--ci-only-push", action="store_true", help="only push UniXNU-ci, keep UniXNU-ace3v unpushed")
    ap.add_argument("--base", type=Path, default=DEFAULT_BASE)
    ap.add_argument("--out-dir", type=Path, default=None)
    ap.add_argument("--out-img", type=Path, default=None)
    ap.add_argument("--boot", action="store_true", help="fastboot boot the produced image if phone in fastboot")
    ap.add_argument("--proxy", default="", help="override proxy, e.g. http://127.0.0.1:7897")
    ap.add_argument("--poll", type=int, default=20)
    args = ap.parse_args()

    git = find_git()
    proxy = find_proxy(args.proxy)
    env = dict(os.environ, GCM_INTERACTIVE="Never", GIT_TERMINAL_PROMPT="0")
    if proxy:
        env["HTTP_PROXY"] = env["HTTPS_PROXY"] = env["http_proxy"] = env["https_proxy"] = proxy
        env["GIT_CONFIG_PARAMETERS"] = f"'http.proxy={proxy}'"

    dev_repo = args.workspace / "UniXNU-ace3v"
    ci_repo = args.workspace / "UniXNU-ci"
    out_dir = args.out_dir or (args.workspace / "ios26-tools" / "out")
    out_dir.mkdir(parents=True, exist_ok=True)
    out_img = args.out_img or (out_dir / "boot_ace3v_ios26_split65.img")

    if not args.skip_push:
        if not args.ci_only_push:
            run_git(git, dev_repo, ["push", "origin", "HEAD:main"], env)
            print(f"[push] UniXNU-ace3v -> {run_git(git, dev_repo, ['rev-parse', '--short', 'HEAD'], env)}", flush=True)
        run_git(git, ci_repo, ["push", "origin", "HEAD:main"], env)
        ci_sha = run_git(git, ci_repo, ["rev-parse", "HEAD"], env)
        print(f"[push] UniXNU-ci -> {ci_sha[:7]}", flush=True)
    else:
        run_git(git, ci_repo, ["fetch", "origin", "main"], env)
        ci_sha = run_git(git, ci_repo, ["rev-parse", "origin/main"], env)

    token = get_token(git, env)
    api = GitHubAPI(token, proxy or env.get("HTTPS_PROXY", ""))
    token = None

    fast_probe = not args.full_build
    dispatch_time = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
    api.req("POST", f"{CI_REPO_API}/actions/workflows/{WORKFLOW}/dispatches",
            {"ref": "main", "inputs": {"fast_probe": fast_probe}})
    print(f"[dispatch] {WORKFLOW} fast_probe={fast_probe}", flush=True)

    run = None
    for _ in range(40):
        time.sleep(5)
        runs = api.req("GET", f"{CI_REPO_API}/actions/workflows/{WORKFLOW}/runs?event=workflow_dispatch&per_page=20")
        for r in runs.get("workflow_runs", []):
            if r.get("head_sha") == ci_sha and r.get("created_at", "") >= dispatch_time:
                run = r
                break
        if run:
            break
    if not run:
        raise SystemExit("Timed out finding dispatched workflow run")
    run_id = run["id"]
    print(f"[run] id={run_id} {run['html_url']}", flush=True)

    last_sig = ""
    while True:
        time.sleep(args.poll)
        r = api.req("GET", f"{CI_REPO_API}/actions/runs/{run_id}")
        sig = f"{r['status']}/{r['conclusion']}"
        detail = ""
        if r["status"] != "completed":
            jobs = api.req("GET", f"{CI_REPO_API}/actions/runs/{run_id}/jobs?per_page=10")
            for j in jobs.get("jobs", []):
                cur = [s["name"] for s in j.get("steps", []) if s.get("status") == "in_progress"]
                if cur:
                    detail = f" | step: {cur[0]}"
        if f"{sig}{detail}" != last_sig:
            print(f"[{time.strftime('%H:%M:%S')}] {sig}{detail}", flush=True)
            last_sig = f"{sig}{detail}"
        if r["status"] == "completed":
            break

    if r["conclusion"] != "success":
        jobs = api.req("GET", f"{CI_REPO_API}/actions/runs/{run_id}/jobs?per_page=50")
        for j in jobs.get("jobs", []):
            if j.get("conclusion") != "success":
                steps = [s["name"] for s in j.get("steps", []) if s.get("conclusion") == "failure"]
                print(f"[fail] job {j['id']} {j['name']} failed steps: {steps}", flush=True)
                blob = api.req("GET", f"{CI_REPO_API}/actions/jobs/{j['id']}/logs", raw=True)
                log_path = out_dir / f"ci-failed-job-{j['id']}.log"
                log_path.write_bytes(blob)
                print(f"[log] saved {log_path} ({len(blob):,} bytes)", flush=True)
        sys.exit(2)

    arts = api.req("GET", f"{CI_REPO_API}/actions/runs/{run_id}/artifacts")
    art = next((a for a in arts.get("artifacts", []) if a["name"] == "ace3v-kernel-linux"), None)
    if not art:
        raise SystemExit("Artifact 'ace3v-kernel-linux' missing in successful run")
    zip_path = out_dir / f"ace3v-kernel-linux-{run_id}.zip"
    zip_path.write_bytes(api.req("GET", art["archive_download_url"], raw=True))
    print(f"[artifact] downloaded {zip_path} ({zip_path.stat().st_size:,} bytes)", flush=True)

    repack = Path(__file__).resolve().parent / "repack_boot.py"
    subprocess.run([sys.executable, str(repack), "--base", str(args.base),
                    "--ci-artifact", str(zip_path), "--out", str(out_img)], check=True)

    if args.boot:
        fb = DEFAULT_FASTBOOT
        out = subprocess.run([str(fb), "devices"], capture_output=True, text=True).stdout
        line = next((ln for ln in out.splitlines() if "\tfastboot" in ln or " fastboot" in ln), None)
        if line:
            serial = line.split()[0]
            print(f"[fastboot] booting {out_img} on {serial}", flush=True)
            subprocess.run([str(fb), "-s", serial, "boot", str(out_img)], check=True)
        else:
            print(f"[fastboot] device not in fastboot. Run manually:\n  \"{fb}\" boot \"{out_img}\"", flush=True)


if __name__ == "__main__":
    main()
