#!/usr/bin/env python3
"""Interactive fprintd verification benchmark; Python standard library only."""

import argparse
import csv
from datetime import datetime, timezone
import getpass
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import shutil
import statistics
import subprocess
import threading
import time


STATUS = re.compile(r"Verify result:\s*(verify-[a-z-]+)")
RETRIES = {"verify-retry-scan", "verify-swipe-too-short",
           "verify-finger-not-centered", "verify-remove-and-retry"}
FINGERS = [f"{hand}-{finger}" for hand in ("left", "right")
           for finger in ("thumb", "index-finger", "middle-finger",
                          "ring-finger", "little-finger")]


def library_status(use_sudo=False):
    """Report configuration separately from observed process mappings."""
    result = dict(pid=None, loaded=[], configured_environment="", error=None)
    try:
        info = subprocess.run(
            ["systemctl", "show", "fprintd.service", "-p", "MainPID", "-p", "Environment"],
            capture_output=True, text=True, timeout=5, check=True)
        properties = dict(line.split("=", 1) for line in info.stdout.splitlines() if "=" in line)
        result["configured_environment"] = properties.get("Environment", "")
        pid = int(properties.get("MainPID", "0"))
        result["pid"] = pid
        if not pid:
            result["error"] = "fprintd is idle/stopped; use status --sudo --start to inspect it."
            return result
        maps_path = Path(f"/proc/{pid}/maps")
        if use_sudo:
            maps = subprocess.run(["sudo", "cat", str(maps_path)], capture_output=True,
                                  text=True, timeout=60, check=True).stdout
        else:
            maps = maps_path.read_text()
        paths = set()
        for line in maps.splitlines():
            parts = line.split(None, 5)
            if len(parts) == 6 and "libfprint-2.so" in parts[5]:
                paths.add(parts[5])
        local = Path(__file__).resolve().parents[1] / "build-local/libfprint/libfprint-2.so.2.0.0"
        local_hash = hashlib.sha256(local.read_bytes()).hexdigest() if local.is_file() else None
        for path in sorted(paths):
            item = dict(path=path, source="unknown", sha256=None)
            if path.endswith(" (deleted)"):
                item["source"] = "replaced/deleted library; restart fprintd"
            else:
                try:
                    item["sha256"] = hashlib.sha256(Path(path).read_bytes()).hexdigest()
                except OSError:
                    pass
                if local_hash and item["sha256"] == local_hash:
                    item["source"] = "matches this checkout's build-local library"
                elif path.startswith("/usr/lib/"):
                    item["source"] = "system library location"
                elif path.startswith("/opt/libfprint-cs9711-test/"):
                    item["source"] = "local test installation; current build-local not confirmed"
            result["loaded"].append(item)
        if not paths:
            result["error"] = "No libfprint mapping found; fprintd may have exited."
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        result["error"] = f"Cannot inspect loaded library: {error}. Try status --sudo."
    return result


def display_library(status):
    print(f'\nActive fprintd PID: {status["pid"] or "none/unknown"}')
    for item in status["loaded"]:
        print(f'  Loaded: {item["path"]}\n  Build: {item["source"]}')
        if item["sha256"]:
            print(f'  File SHA256: {item["sha256"]}')
    if status["error"]:
        print(f'  {status["error"]}')
    print(f'  Configured environment: {status["configured_environment"] or "(none)"}')
    print("  Configuration alone does not prove which library is loaded.")


def trial_instructions(kind, finger, wrong_fingers, index):
    """Return a repeatable placement and plain-language instructions."""
    if kind == "impostor":
        physical = wrong_fingers[index % len(wrong_fingers)]
        return physical, (
            f'Use your {physical.replace("-", " ").upper()} instead of your '
            f'{finger.replace("-", " ")}.\n'
            'Place it normally, centered and flat. Do not deliberately make a poor scan.\n'
            'Expected result: NO MATCH (this is the wrong-finger test).')
    placement = ("normal", "normal", "normal", "slightly shifted", "slightly rotated")[index % 5]
    directions = {
        "normal": "Place the fingertip centered and flat, as you normally unlock.",
        "slightly shifted": "Move the fingertip about 1 mm to the side of your normal position; keep contact.",
        "slightly rotated": "Rotate the fingertip about 10 degrees from your normal position; keep it centered.",
    }
    return f"{finger}: {placement}", (
        f'Use your enrolled {finger.replace("-", " ").upper()}.\n'
        f'{directions[placement]}\n'
        'Expected result: MATCH (the same enrolled finger, with this placement).')


def explain_outcome(kind, outcome):
    if outcome == "match":
        return "PASS: enrolled finger accepted." if kind == "genuine" else "FALSE ACCEPT: wrong finger accepted."
    if outcome == "no-match":
        return "FALSE REJECT: enrolled finger rejected." if kind == "genuine" else "PASS: wrong finger rejected."
    return {"timeout": "TIMEOUT: no completed decision; not counted as a rejection.",
            "error": "ERROR: verification failed; not counted as a rejection.",
            "interrupted": "STOPPED: unfinished session saved separately."}[outcome]


def trial_schedule(kind, count, finger, wrong_fingers):
    """Keep the existing trial mix, grouped by placement or physical finger."""
    trials = [trial_instructions(kind, finger, wrong_fingers, i) for i in range(count)]
    order = list(dict.fromkeys(presentation for presentation, _ in trials))
    return sorted(trials, key=lambda trial: order.index(trial[0]))


def verify(command, timeout, log_path):
    """Keep all status events, but count only the final decision per session."""
    started = time.monotonic()
    events = queue.Queue()
    env = dict(os.environ, LC_ALL="C", LANG="C")
    process = subprocess.Popen(command, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, text=True,
                               errors="replace", env=env)

    def read_output():
        for line in process.stdout:
            events.put(line)
        events.put(None)

    reader = threading.Thread(target=read_output, daemon=True)
    reader.start()
    statuses = []
    timed_out = False
    interrupted = False
    with log_path.open("x") as log:
        try:
            while True:
                remaining = timeout - (time.monotonic() - started)
                if remaining <= 0:
                    timed_out = True
                    break
                try:
                    line = events.get(timeout=min(remaining, 0.2))
                except queue.Empty:
                    continue
                if line is None:
                    break
                print(line, end="", flush=True)
                log.write(line)
                log.flush()
                statuses.extend(STATUS.findall(line))
                if any(status in RETRIES for status in STATUS.findall(line)):
                    print("RETRY: lift your finger, then touch again with the SAME finger and placement.", flush=True)
        except KeyboardInterrupt:
            interrupted = True
        finally:
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            reader.join(timeout=1)
            while not events.empty():
                line = events.get_nowait()
                if line is not None:
                    log.write(line)
                    statuses.extend(STATUS.findall(line))
            process.stdout.close()

    decisions = [s for s in statuses if s in {"verify-match", "verify-no-match"}]
    if interrupted:
        outcome = "interrupted"
    elif timed_out:
        outcome = "timeout"
    elif len(decisions) == 1 and all(s in RETRIES or s == decisions[0] for s in statuses):
        outcome = "match" if decisions[0] == "verify-match" else "no-match"
    else:
        outcome = "error"
    return dict(outcome=outcome, seconds=round(time.monotonic() - started, 3),
                retries=sum(s in RETRIES for s in statuses),
                statuses=";".join(statuses), returncode=process.returncode)


def summarize(rows):
    summary = {}
    for kind in ("genuine", "impostor"):
        group = [r for r in rows if r["kind"] == kind]
        completed = [r for r in group if r["outcome"] in ("match", "no-match")]
        bad = "no-match" if kind == "genuine" else "match"
        errors = sum(r["outcome"] == bad for r in completed)
        times = [float(r["seconds"]) for r in completed]
        summary[kind] = dict(
            sessions=len(group), completed=len(completed), wrong_decisions=errors,
            error_rate=errors / len(completed) if completed else None,
            retries=sum(int(r["retries"]) for r in group),
            timeouts=sum(r["outcome"] == "timeout" for r in group),
            errors=sum(r["outcome"] == "error" for r in group),
            interrupted=sum(r["outcome"] == "interrupted" for r in group),
            median_session_seconds=statistics.median(times) if times else None)
    return summary


def display(label, summary):
    print(f"\n{label}")
    for kind, title in (("genuine", "False rejects"), ("impostor", "False accepts")):
        s = summary[kind]
        rate = f'{s["error_rate"]:.1%}' if s["error_rate"] is not None else "n/a"
        timing = (f'{s["median_session_seconds"]:.2f}s'
                  if s["median_session_seconds"] is not None else "n/a")
        print(f'  {title}: {s["wrong_decisions"]}/{s["completed"]} ({rate}); '
              f'median session {timing}')
        print(f'    Sessions {s["sessions"]}, retry events {s["retries"]}, '
              f'timeouts {s["timeouts"]}, errors {s["errors"]}, '
              f'interrupted {s["interrupted"]}')
    print("  Timing includes device startup, finger placement and any retries; "
          "it is not matcher CPU time.")


def positive(value):
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return number


def run(args):
    if not shutil.which("fprintd-verify"):
        raise SystemExit("fprintd-verify is missing; install fprintd first.")
    if not os.isatty(0):
        raise SystemExit("Run this interactively in a terminal.")
    output = args.output.expanduser().resolve()
    output.mkdir(parents=True, exist_ok=False, mode=0o700)
    command = ["fprintd-verify", "--finger", args.finger, args.user]
    metadata = dict(label=args.label, username=args.user, enrolled_finger=args.finger,
                    wrong_fingers=args.wrong_fingers, command=command,
                    started_utc=datetime.now(timezone.utc).isoformat(),
                    note=args.note, requested_genuine=args.genuine,
                    requested_impostor=args.impostor, timeout_seconds=args.timeout)
    (output / "metadata.json").write_text(json.dumps(metadata, indent=2) + "\n")
    print(f"Results: {output}")
    print(f"Target enrollment: {args.user}, {args.finger}.")
    print("Uses the library currently loaded by fprintd; the label does not switch it.")
    print("Keep the same enrollment across runs. No enrollments or services are changed.")
    print("Each session may contain capture retries. Lift your finger between sessions.")
    display_library(library_status(args.sudo_status))
    rows = []
    previous_presentation = None
    previous_library = None
    fields = ["trial", "kind", "presentation", "outcome", "seconds", "retries",
              "statuses", "returncode", "log"]
    try:
        with (output / "trials.csv").open("x", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields)
            writer.writeheader()
            handle.flush()
            for kind, count in (("genuine", args.genuine), ("impostor", args.impostor)):
                schedule = trial_schedule(kind, count, args.finger, args.wrong_fingers)
                for presentation, instructions in schedule:
                    if presentation != previous_presentation:
                        block_size = sum(p == presentation for p, _ in schedule)
                        block_step = 0
                        print(f'\n=== {presentation.replace("-", " ").upper()}: {block_size} repeats ===')
                        print(instructions)
                        print("Repeat this SAME finger and placement for the entire block.")
                        previous_presentation = presentation
                    block_step += 1
                    print(f'\nRepeat {block_step}/{block_size} | Total {len(rows) + 1}/{args.genuine + args.impostor}')
                    prompt = "Lift finger. Enter = next touch, q = finish: "
                    if input(prompt).strip().lower() == "q":
                        return
                    trial = len(rows) + 1
                    log_name = f"trial-{trial:04d}.log"
                    print("Touch now; same finger and placement. Hold still.", flush=True)
                    result = verify(command, args.timeout, output / log_name)
                    print(f'\n{explain_outcome(kind, result["outcome"])}')
                    print("LIFT YOUR FINGER OFF the sensor before the next step.", flush=True)
                    active = library_status(args.sudo_status)
                    (output / f"trial-{trial:04d}-library.json").write_text(
                        json.dumps(active, indent=2) + "\n")
                    identity = (active["loaded"], active["error"], active["configured_environment"])
                    if identity != previous_library:
                        display_library(active)
                        previous_library = identity
                    row = dict(trial=trial, kind=kind, presentation=presentation,
                               log=log_name, **result)
                    rows.append(row)
                    writer.writerow(row)
                    handle.flush()
                    print(f'Outcome: {result["outcome"]}; {result["seconds"]:.2f}s')
                    if result["outcome"] == "interrupted":
                        return
                    if result["outcome"] == "error":
                        print("Stopping on a device/CLI error. Check the trial log, then start a new run.")
                        return
    except (KeyboardInterrupt, EOFError):
        print("\nStopped; completed sessions have been saved.")
    finally:
        summary = summarize(rows)
        (output / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
        display(args.label, summary)
        print("Small personal trials do not establish a security-grade false-accept rate.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    collect = modes.add_parser("run", help="collect prompted hardware trials")
    collect.add_argument("--label", required=True, help="e.g. baseline or patched")
    collect.add_argument("--finger", required=True, choices=FINGERS)
    collect.add_argument("--wrong-fingers", required=True, nargs="+", choices=FINGERS,
                         help="physical fingers to present during impostor trials")
    collect.add_argument("--user", default=getpass.getuser())
    collect.add_argument("--genuine", type=positive, default=50)
    collect.add_argument("--impostor", type=positive, default=50)
    collect.add_argument("--timeout", type=positive, default=30)
    collect.add_argument("--output", type=Path, required=True, help="new results directory")
    collect.add_argument("--note", default="", help="library version/path and test conditions")
    collect.add_argument("--sudo-status", action="store_true",
                         help="use sudo only to read fprintd's process mappings")
    status = modes.add_parser("status", help="show the library actually loaded by fprintd")
    status.add_argument("--sudo", action="store_true", help="read protected process mappings via sudo")
    status.add_argument("--start", action="store_true",
                        help="start fprintd before inspecting it (uses sudo with --sudo)")
    compare = modes.add_parser("compare", help="summarize saved runs side by side")
    compare.add_argument("directories", type=Path, nargs="+")
    args = parser.parse_args()
    try:
        if args.mode == "run":
            if args.finger in args.wrong_fingers:
                parser.error("--wrong-fingers must exclude the target enrolled finger")
            run(args)
        elif args.mode == "status":
            if args.start:
                command = ["systemctl", "start", "fprintd.service"]
                if args.sudo:
                    command.insert(0, "sudo")
                subprocess.run(command, check=True)
            display_library(library_status(args.sudo))
        else:
            for directory in args.directories:
                metadata = json.loads((directory / "metadata.json").read_text())
                with (directory / "trials.csv").open(newline="") as handle:
                    rows = list(csv.DictReader(handle))
                display(f'{metadata["label"]} ({directory})', summarize(rows))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f"Error: {error}\n")


if __name__ == "__main__":
    main()
