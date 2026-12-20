"""Deploy, rollback, and live-monitor Quest 3 experiment patches via ADB."""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "work" / "out"
OUT_FULL_DIR = ROOT / "work" / "out_full"
PKG = "com.Virtuos.R6DLM"
PAK_NAME = "pakchunk999-Android_ASTC_P.pak"
OBB_NAME = "patch.21.12297.com.Virtuos.R6DLM.obb"

REMOTE_PAKS_DIR = f"/sdcard/Android/data/{PKG}/files/UE4Game/Mohab/Mohab/Content/Paks"
REMOTE_PAK_PATH = f"{REMOTE_PAKS_DIR}/{PAK_NAME}"
REMOTE_OBB_PATH = f"/sdcard/Android/obb/{PKG}/{OBB_NAME}"


def run_adb(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    cmd = ["adb", *args]
    return subprocess.run(cmd, text=True, capture_output=True, check=check)


def cmd_clean(_args: argparse.Namespace) -> None:
    run_adb("shell", f"rm -f {REMOTE_PAK_PATH} /sdcard/Android/obb/{PKG}/patch.2[1-9].*.obb /sdcard/Android/obb/{PKG}/patch.[3-9][0-9].*.obb", check=False)
    print(f"[OK] Removed loose _P.pak and all custom patch.21+ OBBs. Quest 3 is back to stock.")


def cmd_deploy_full(args: argparse.Namespace) -> None:
    obbs = sorted(OUT_FULL_DIR.glob("patch.*.obb"), key=lambda p: int(p.name.split(".")[1]))
    if not obbs:
        sys.exit(f"No OBB shards found in {OUT_FULL_DIR}")
    total_mb = sum(p.stat().st_size for p in obbs) / 1024 / 1024
    print(f"Found {len(obbs)} full-game OBB shards ({total_mb / 1024:.2f} GB total):")
    for p in obbs:
        print(f"  - {p.name} ({p.stat().st_size / 1024 / 1024:.1f} MB)")

    # Remove old custom patch.21+ OBBs first so free-space calculation is accurate
    run_adb("shell", f"rm -f {REMOTE_PAK_PATH} /sdcard/Android/obb/{PKG}/patch.2[1-9].*.obb /sdcard/Android/obb/{PKG}/patch.[3-9][0-9].*.obb", check=False)

    df = run_adb("shell", "df -k /sdcard | tail -n 1")
    avail_kb = int(df.stdout.split()[3])
    avail_mb = avail_kb / 1024.0
    print(f"Quest 3 available space after clearing old mods: {avail_mb / 1024:.2f} GB")
    if avail_mb < total_mb + 1024.0:
        sys.exit(
            f"ERROR: Need at least {(total_mb + 1024) / 1024:.2f} GB free (including 1 GB OS headroom), "
            f"but Quest 3 only has {avail_mb / 1024:.2f} GB free! Please free up space on Quest 3 first."
        )

    for i, obb in enumerate(obbs, 1):
        remote = f"/sdcard/Android/obb/{PKG}/{obb.name}"
        print(f"[{i}/{len(obbs)}] Pushing {obb.name} ({obb.stat().st_size / 1024 / 1024:.1f} MB)...")
        r = run_adb("push", str(obb), remote)
        print(" ", r.stdout.strip())
    print(f"[DONE] All {len(obbs)} full-game OBBs deployed cleanly to Quest 3!")


def cmd_deploy(args: argparse.Namespace) -> None:
    # Clean both paths first so they never conflict
    run_adb("shell", f"rm -f {REMOTE_PAK_PATH} {REMOTE_OBB_PATH}", check=False)
    if args.mode == "paks":
        local_pak = OUT_DIR / PAK_NAME
        if not local_pak.exists():
            sys.exit(f"Missing {local_pak}; run tools/build_normandy_exp_v1.py first.")
        run_adb("shell", f"mkdir -p {REMOTE_PAKS_DIR}")
        r = run_adb("push", str(local_pak), REMOTE_PAK_PATH)
        print(r.stdout.strip())
        print(f"[OK] Deployed loose _P.pak -> {REMOTE_PAK_PATH}")
    else:
        local_obb = OUT_DIR / OBB_NAME
        if not local_obb.exists():
            sys.exit(f"Missing {local_obb}; run tools/build_normandy_exp_v1.py first.")
        r = run_adb("push", str(local_obb), REMOTE_OBB_PATH)
        print(r.stdout.strip())
        print(f"[OK] Deployed patch.21 OBB -> {REMOTE_OBB_PATH}")


def cmd_status(_args: argparse.Namespace) -> None:
    r = run_adb("shell", f"ls -lh {REMOTE_PAK_PATH} {REMOTE_OBB_PATH} 2>&1", check=False)
    print(r.stdout.strip())


def cmd_monitor(args: argparse.Namespace) -> None:
    log_path = ROOT / "work" / "last_q3_run.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    print(f"Monitoring {PKG} for {args.duration}s -> {log_path} (Ctrl+C to stop)...")
    run_adb("logcat", "-c", check=False)
    proc = subprocess.Popen(
        ["adb", "logcat", "-v", "time"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
    )
    pattern = re.compile(
        r"(VrApi|FPS=|OVRPlugin|Foveat|Fatal|SIGSEGV|SIGABRT|Assertion|Pak|OBB|patch\.21|pakchunk999|LowMemory|OutOfMemory|GameActivity)",
        re.IGNORECASE,
    )
    start = time.time()
    last_mem = 0.0
    try:
        assert proc.stdout is not None
        with open(log_path, "w", encoding="utf-8") as lf:
            for line in proc.stdout:
                now = time.time()
                if args.duration > 0 and (now - start) >= args.duration:
                    break
                if pattern.search(line):
                    s = line.rstrip()
                    print(s)
                    lf.write(s + "\n")
                    lf.flush()
                if now - last_mem >= 5.0:
                    last_mem = now
                    mem = run_adb("shell", f"dumpsys meminfo {PKG} | grep -E 'TOTAL PSS|TOTAL RSS|Native Heap|Graphics'", check=False)
                    if mem.stdout.strip():
                        print("--- MEMINFO ---")
                        lf.write("--- MEMINFO ---\n")
                        for ml in mem.stdout.strip().splitlines()[:6]:
                            print(" ", ml)
                            lf.write("  " + ml + "\n")
                        lf.flush()
    except KeyboardInterrupt:
        pass
    finally:
        proc.terminate()


def main() -> None:
    ap = argparse.ArgumentParser(description="Quest 3 Normandy experiment deployer & monitor")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_dep = sub.add_parser("deploy", help="Push single experiment patch to Quest 3")
    p_dep.add_argument("--mode", choices=["paks", "obb"], default="paks")
    p_dep.set_defaults(func=cmd_deploy)

    p_depf = sub.add_parser("deploy-full", help="Push all full-game sharded OBBs (work/out_full) to Quest 3")
    p_depf.set_defaults(func=cmd_deploy_full)

    p_cln = sub.add_parser("clean", help="Remove experiment patch from Quest 3 (restore stock)")
    p_cln.set_defaults(func=cmd_clean)

    p_st = sub.add_parser("status", help="Check installed patch files on Quest 3")
    p_st.set_defaults(func=cmd_status)

    p_mon = sub.add_parser("monitor", help="Live monitor VrApi FPS, RAM, and errors")
    p_mon.add_argument("--duration", type=int, default=60, help="Seconds to monitor (0=infinite)")
    p_mon.set_defaults(func=cmd_monitor)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
