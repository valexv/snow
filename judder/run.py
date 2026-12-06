#!/usr/bin/env python3
"""Runs a judder test on this host and pushes its summary to the judder-results branch.

    python3 judder/run.py WORKSPACE_OR_ROM [options]

Builds the release frontend, runs it with the judder log while the guest's cursor moves in
a circle by itself (or by hand, with --manual), quits after the run, analyzes the log and
writes a summary: the host, the commit, the settings and the analyzer's report. The summary
is committed to the judder-results branch of origin as results/<time>-<host>-<label>.txt,
without touching the checkout, and pushed. --no-push keeps it local.

With --ab, it runs twice, frame choice off and on, into one summary.
"""
import argparse
import datetime
import gzip
import os
import platform
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BRANCH = "judder-results"


def git(*args, env=None, input=None):
    return subprocess.run(
        ["git", *args], cwd=ROOT, env=env, input=input, text=True, capture_output=True, check=True
    ).stdout.strip()


def host_name():
    system = platform.system()
    if system == "Darwin":
        return "macos"
    if system == "Linux":
        return "linux-" + (os.environ.get("XDG_SESSION_TYPE") or "unknown")
    return system.lower()


def host_info():
    lines = [f"OS: {platform.platform()}", f"Machine: {platform.machine()}"]
    if platform.system() == "Linux":
        lines.append(f"Session: {os.environ.get('XDG_SESSION_TYPE', '?')}")
        lines.append(f"Desktop: {os.environ.get('XDG_CURRENT_DESKTOP', '?')}")
    return lines


def build():
    print("Building...", flush=True)
    subprocess.run(
        ["cargo", "build", "--release", "-p", "snow_frontend_egui"], cwd=ROOT, check=True
    )
    exe = ROOT / "target" / "release" / ("snowemu.exe" if os.name == "nt" else "snowemu")
    if not exe.exists():
        sys.exit(f"No binary at {exe}")
    return exe


def run_once(exe, workspace, args, choice_off, log, extra=None):
    env = dict(os.environ)
    env["SNOW_JUDDER_LOG"] = str(log)
    env["SNOW_JUDDER_SECONDS"] = str(args.warmup + args.seconds)
    if not args.manual:
        env["SNOW_JUDDER_AUTOMOVE"] = str(args.warmup)
    if args.cutoff_us is not None:
        env["SNOW_FRAME_CUTOFF_US"] = str(args.cutoff_us)
    if args.source:
        env["SNOW_FRAME_SOURCE"] = args.source
    for item in args.env:
        name, _, value = item.partition("=")
        env[name] = value
    env.pop("SNOW_FRAME_CHOICE_OFF", None)
    if choice_off:
        env["SNOW_FRAME_CHOICE_OFF"] = "1"
    if extra:
        name, _, value = extra.partition("=")
        env[name] = value
    what = "move the mouse steadily over the screen" if args.manual else "hands off"
    print(
        f"Running {args.warmup + args.seconds:g}s (frame choice {'off' if choice_off else 'on'}): "
        f"{what} from {args.warmup:g}s",
        flush=True,
    )
    subprocess.run([str(exe), str(workspace)], cwd=ROOT, env=env, check=False)
    report = subprocess.run(
        [sys.executable, str(ROOT / "judder" / "judder_analyze.py"), str(log), str(args.warmup)],
        text=True,
        capture_output=True,
    )
    return report.stdout + report.stderr


def push(name, text, label, logs=()):
    """Commits the summary, and any logs (gzipped), to the results branch on origin, through
    a separate index, so the checkout and its index stay as they are"""
    path = f"results/{name}"
    for attempt in range(3):
        subprocess.run(["git", "fetch", "-q", "origin", BRANCH], cwd=ROOT, capture_output=True)
        try:
            parent = git("rev-parse", "--verify", "-q", f"origin/{BRANCH}")
        except subprocess.CalledProcessError:
            parent = None
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, GIT_INDEX_FILE=str(Path(tmp) / "index"))
            if parent:
                git("read-tree", parent, env=env)
            blob = git("hash-object", "-w", "--stdin", input=text)
            git("update-index", "--add", "--cacheinfo", f"100644,{blob},{path}", env=env)
            for log in logs:
                gz = Path(tmp) / (log.name + ".gz")
                gz.write_bytes(gzip.compress(log.read_bytes()))
                blob = git("hash-object", "-w", str(gz))
                info = f"100644,{blob},results/logs/{gz.name}"
                git("update-index", "--add", "--cacheinfo", info, env=env)
            tree = git("write-tree", env=env)
        commit = git(
            "commit-tree", tree, *(["-p", parent] if parent else []), "-m", f"Results: {label}"
        )
        pushed = subprocess.run(
            ["git", "push", "-q", "origin", f"{commit}:refs/heads/{BRANCH}"],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        if pushed.returncode == 0:
            print(f"Pushed {path} to {BRANCH}")
            return
        print(f"Push failed (attempt {attempt + 1}): {pushed.stderr.strip()}")
    sys.exit("Could not push the summary; it is kept locally")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("workspace", help="workspace or ROM to start (a Mac Plus, to compare runs)")
    p.add_argument("--label", default="", help="a word or two for the summary's name")
    p.add_argument("--seconds", type=float, default=45, help="length of the measured run")
    p.add_argument("--warmup", type=float, default=20, help="time to boot, left out of the figures")
    p.add_argument("--manual", action="store_true", help="move the mouse yourself")
    p.add_argument("--cutoff-us", type=int, help="SNOW_FRAME_CUTOFF_US for the frame choice")
    p.add_argument("--choice-off", action="store_true", help="frame choice off")
    p.add_argument("--ab", action="store_true", help="run with frame choice off, then on")
    p.add_argument("--notes", default="", help="anything else to record (display, refresh rate)")
    p.add_argument("--no-push", action="store_true", help="keep the summary local")
    p.add_argument("--push-logs", action="store_true", help="push the logs too, gzipped")
    p.add_argument("--source", choices=["estimate"], help="SNOW_FRAME_SOURCE: force the estimate")
    p.add_argument(
        "--env", action="append", default=[], metavar="NAME=VALUE",
        help="an environment variable for the run (repeatable), as SNOW_WIN_VSYNC=1",
    )
    p.add_argument(
        "--each-env", metavar="NAME=V1,V2,...",
        help="run once with each value of this variable, as SNOW_WIN_PRESENT=vsync,finish",
    )
    p.add_argument(
        "--ab-env", metavar="NAME=VALUE",
        help="run twice, without and with this variable, instead of frame choice off and on",
    )
    args = p.parse_args()

    workspace = Path(args.workspace).expanduser().resolve()
    if not workspace.exists():
        sys.exit(f"No such file: {workspace}")
    exe = build()

    now = datetime.datetime.now()
    host = host_name()
    label = "-".join(x for x in [host, args.label.replace(" ", "-")] if x)
    commit = git("rev-parse", "--short", "HEAD")
    dirty = " (uncommitted changes)" if git("status", "--porcelain", "--untracked-files=no") else ""
    out_dir = ROOT / "judder" / "logs"
    out_dir.mkdir(exist_ok=True)

    if args.each_env:
        name, _, values = args.each_env.partition("=")
        variants = [(args.choice_off, f"{name}={v}", f"{name}={v}") for v in values.split(",")]
    elif args.ab_env:
        # (frame choice off, extra variable, name)
        variants = [(args.choice_off, None, "without " + args.ab_env),
                    (args.choice_off, args.ab_env, "with " + args.ab_env)]
    elif args.ab:
        variants = [(True, None, "Frame choice OFF"), (False, None, "Frame choice ON")]
    else:
        variants = [(args.choice_off, None, f"Frame choice {'OFF' if args.choice_off else 'ON'}")]
    logs = []
    lines = [
        f"Judder test {now:%Y-%m-%d %H:%M:%S}, {label}",
        f"Commit: {commit} on {git('rev-parse', '--abbrev-ref', 'HEAD')}{dirty}",
        *host_info(),
        f"Workspace: {workspace.name}",
        f"Run: {args.seconds:g}s after {args.warmup:g}s warm-up, "
        f"{'manual mouse' if args.manual else 'automatic circle at 125 Hz'}",
        f"Cutoff: {args.cutoff_us if args.cutoff_us is not None else 'default'}",
        f"Refresh source: {args.source or 'default'}",
        f"Environment: {' '.join(args.env) or 'default'}",
    ]
    if args.notes:
        lines.append(f"Notes: {args.notes}")
    for n, (choice_off, extra, title) in enumerate(variants):
        log = out_dir / f"{now:%Y%m%d-%H%M%S}-{label}-{n + 1}.csv"
        report = run_once(exe, workspace, args, choice_off, log, extra)
        logs.append(log)
        lines += ["", f"===== {title} =====", report.rstrip()]
    text = "\n".join(lines) + "\n"

    name = f"{now:%Y%m%d-%H%M%S}-{label}.txt"
    (out_dir / name).write_text(text, encoding="utf-8")
    print(text)
    print(f"Summary: {out_dir / name}")
    if not args.no_push:
        push(name, text, label, logs if args.push_logs else ())


if __name__ == "__main__":
    main()
