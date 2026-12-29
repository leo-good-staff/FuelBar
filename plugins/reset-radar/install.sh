#!/usr/bin/env bash
set -euo pipefail
umask 077

dry=0
launch=1
remove=0
for arg in "$@"; do
    case "$arg" in
        --dry-run) dry=1 ;;
        --no-launchd) launch=0 ;;
        --uninstall) remove=1 ;;
        *) echo "Usage: ./install.sh [--dry-run] [--no-launchd] [--uninstall]" >&2; exit 64 ;;
    esac
done

source_dir="$(cd "$(dirname "$0")" && pwd)"
dest="$HOME/.local/share/ai-quota-reset-radar"
script="$dest/reset_radar.py"
link="$HOME/.local/bin/ai-quota-reset-radar"
quota_home="${AI_QUOTA_HOME:-$HOME/.config/ai-quota-hud}"
radar="$quota_home/reset-radar.json"
state="$quota_home/reset-radar-state.json"
lock="$quota_home/reset-radar.lock"
run_lock="$quota_home/reset-radar-run.lock"
log="$dest/radar.err.log"
label=tech.luban.ai-quota-reset-radar
plist="$HOME/Library/LaunchAgents/$label.plist"
domain="gui/$(id -u)"

if ((dry)); then
    echo "[dry-run] reset-radar $dest launchd=$launch uninstall=$remove"
    exit 0
fi
py="${PYTHON_BIN:-$(command -v python3)}"
"$py" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)'
if [[ -e "$link" || -L "$link" ]] && [[ "$(readlink "$link" || true)" != "$script" ]]; then
    echo "Existing reset-radar command is managed elsewhere. No changes made." >&2
    exit 1
fi
if [[ -e "$plist" || -L "$plist" ]]; then
    "$py" - "$plist" "$label" "$script" <<'PY'
import os
import plistlib
import sys

path, expected_label, expected_script = sys.argv[1:]
try:
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as handle:
        document = plistlib.load(handle)
    arguments = document.get("ProgramArguments")
    valid = (
        document.get("Label") == expected_label
        and isinstance(arguments, list)
        and len(arguments) == 3
        and arguments[1] == expected_script
        and arguments[2] == "run"
    )
except Exception:
    valid = False
if not valid:
    print("Existing reset-radar LaunchAgent is managed elsewhere. No changes made.", file=sys.stderr)
    raise SystemExit(1)
PY
fi

bootout_and_wait() {
    local attempt
    launchctl bootout "$domain/$label" 2>/dev/null || true
    # launchd may still list the job while it is shutting down.
    for ((attempt = 0; attempt < 60; attempt++)); do
        if ! launchctl print "$domain/$label" >/dev/null 2>&1; then
            return 0
        fi
        sleep 0.05
    done
    ! launchctl print "$domain/$label" >/dev/null 2>&1
}

if ((remove)); then
    if ((launch)) && ! bootout_and_wait; then
        echo "reset-radar LaunchAgent is still loaded; managed files were not removed." >&2
        exit 1
    fi
    "$py" - "$lock" "$run_lock" "$script" "$link" "$plist" "$radar" "$state" "$dest" <<'PY'
import fcntl
import os
import shlex
import shutil
import subprocess
import sys
import time

lock_path, run_lock_path, expected_script, link, plist, radar, state, dest = sys.argv[1:]
lock_paths = (run_lock_path, lock_path)


def writer_command(arguments):
    if not arguments:
        return False
    expected = os.path.realpath(expected_script)
    if os.path.realpath(arguments[0]) == expected:
        return len(arguments) > 1 and arguments[1] in {"run", "once"}
    if not os.path.basename(arguments[0]).startswith("python"):
        return False
    for index, argument in enumerate(arguments[1:], 1):
        if not argument.startswith("-"):
            return (
                index + 1 < len(arguments) and os.path.realpath(argument) == expected
                and arguments[index + 1] in {"run", "once"}
            )
    return False


def writers():
    result = subprocess.run(["ps", "-axo", "pid=,stat=,command="], capture_output=True, text=True)
    found = set()
    for line in result.stdout.splitlines():
        fields = line.strip().split(None, 2)
        if len(fields) != 3 or fields[1].startswith("Z"):
            continue
        try:
            if writer_command(shlex.split(fields[2])):
                found.add(int(fields[0]))
        except ValueError:
            continue
    return found


def lock_writer(pid):
    result = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True)
    return result.returncode == 0 and writer_command(shlex.split(result.stdout.strip()))


deadline = time.monotonic() + 5.0
terminated = set()
while time.monotonic() < deadline:
    held = []
    try:
        for path in lock_paths:
            fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                held.append(fd)
            except BlockingIOError:
                try:
                    pid = int(os.read(fd, 64).decode("ascii").strip())
                    if pid not in terminated and lock_writer(pid):
                        os.kill(pid, 15)
                        terminated.add(pid)
                except (ValueError, OSError):
                    pass
                os.close(fd)
                break
        if len(held) == len(lock_paths) and not writers():
            for path in (link, plist, radar, state):
                try:
                    os.unlink(path)
                except FileNotFoundError:
                    pass
            try:
                shutil.rmtree(dest)
            except FileNotFoundError:
                pass
            for path in lock_paths:
                try:
                    os.unlink(path)
                except FileNotFoundError:
                    pass
            for fd in held:
                os.close(fd)
            raise SystemExit(0)
    except OSError:
        pass
    for fd in held:
        os.close(fd)
    time.sleep(0.05)
print("reset-radar writer or lock is still active; managed files were not removed.", file=sys.stderr)
raise SystemExit(1)
PY
    exit 0
fi

mkdir -p "$dest" "$(dirname "$link")" "$(dirname "$plist")" "$quota_home"
"$py" - "$source_dir/scripts/reset_radar.py" "$script" "$plist" "$label" "$log" "$py" <<'PY'
import os
import pathlib
import plistlib
import sys

source, destination, plist_path, label, log_path, python = sys.argv[1:]
raw = pathlib.Path(source).read_bytes()
raw = f"#!{python}\n".encode() + raw.split(b"\n", 1)[1]


def atomic_write(path, payload, mode):
    path = pathlib.Path(path)
    if path.is_symlink():
        raise OSError("managed path must not be a symlink")
    temp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(temp, flags, mode)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
            os.fchmod(handle.fileno(), mode)
        if path.is_symlink():
            raise OSError("managed path became a symlink")
        os.replace(temp, path)
        os.chmod(path, mode, follow_symlinks=False)
    finally:
        try:
            temp.unlink()
        except FileNotFoundError:
            pass


atomic_write(destination, raw, 0o755)
plist = {
    "Label": label,
    "ProgramArguments": [python, destination, "run"],
    "RunAtLoad": True,
    "KeepAlive": True,
    "ProcessType": "Standard",
    "StandardOutPath": "/dev/null",
    "StandardErrorPath": log_path,
}
import io
buffer = io.BytesIO()
plistlib.dump(plist, buffer)
atomic_write(plist_path, buffer.getvalue(), 0o600)

flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
fd = os.open(log_path, flags, 0o600)
with os.fdopen(fd, "r+b") as handle:
    os.fchmod(handle.fileno(), 0o600)
    handle.seek(0, os.SEEK_END)
    size = handle.tell()
    if size > 524288:
        handle.seek(-524288, os.SEEK_END)
        tail = handle.read(524288)
        handle.seek(0)
        handle.write(tail)
        handle.truncate(524288)
        handle.flush()
        os.fsync(handle.fileno())
PY
ln -sfn "$script" "$link"
if ((launch)); then
    if ! bootout_and_wait; then
        echo "reset-radar LaunchAgent could not be unloaded before reinstall." >&2
        exit 1
    fi
    launchctl bootstrap "$domain" "$plist"
fi
echo "reset-radar installed. Sidecar: $radar"
