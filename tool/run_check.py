"""Run a non-interactive check, save its full log, and print a bounded tail."""

import argparse
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import time

TAIL_BYTES = 3072
TAIL_LINES = 12
LOG_PREFIX = "bangbang-check-"
LOG_MAX_AGE = 24 * 60 * 60
LOG_MAX_COUNT = 8
LOG_MAX_BYTES = 64 * 1024 * 1024
LOG_GRACE = 60


def prune_logs(current):
    """Prune completed logs from this runner while leaving active captures alone."""
    now = time.time()
    files = []
    failures = 0
    owner = os.getuid() if hasattr(os, "getuid") else None
    pattern = LOG_PREFIX + "[a-z0-9_]" * 8 + ".log"
    for path in current.parent.glob(pattern):
        if path == current:
            continue
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        except OSError:
            failures += 1
            continue
        if stat.S_ISREG(info.st_mode) and (owner is None or info.st_uid == owner):
            files.append((info.st_mtime, info.st_size, path))

    kept_count = 1
    kept_bytes = current.stat().st_size
    for modified, size, path in sorted(files, reverse=True):
        age = now - modified
        within_budget = kept_count < LOG_MAX_COUNT and kept_bytes + size <= LOG_MAX_BYTES
        if age < LOG_GRACE or (age < LOG_MAX_AGE and within_budget):
            kept_count += 1
            kept_bytes += size
            continue
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            failures += 1
    if failures:
        print(f"Could not clean {failures} old check log(s).", file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    command = parser.parse_args().command
    if command[:1] == ["--"]:
        command = command[1:]
    if not command:
        parser.error("provide the command after --")

    log = tempfile.NamedTemporaryFile(
        prefix=LOG_PREFIX, suffix=".running", delete=False
    )
    pending = Path(log.name)
    completed = pending.with_suffix(".log")
    print(f"Full log: {completed}", flush=True)
    try:
        with log:
            try:
                result = subprocess.run(
                    command, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT
                )
            except OSError as error:
                print(f"Could not start check: {error}", file=sys.stderr)
                return 127 if isinstance(error, FileNotFoundError) else 126

            size = log.seek(0, os.SEEK_END)
            start = max(0, size - TAIL_BYTES)
            log.seek(start)
            tail = log.read(TAIL_BYTES).decode("utf-8", errors="replace").splitlines()
            if start or len(tail) > TAIL_LINES:
                print(f"Showing the last {TAIL_LINES} lines within {TAIL_BYTES} bytes.")
            if tail:
                print("\n".join(tail[-TAIL_LINES:]))
    finally:
        try:
            os.utime(pending)
            pending.replace(completed)
            prune_logs(completed)
        except OSError as error:
            print(f"Could not finalize or clean check logs: {error}", file=sys.stderr)
            if pending.exists():
                print(f"Check output is at: {pending}", file=sys.stderr)

    status = result.returncode
    exit_code = status if status >= 0 else 128 - status
    print(f"Exit status: {exit_code}")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
