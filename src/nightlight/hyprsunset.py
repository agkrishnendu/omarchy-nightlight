"""Talking to hyprsunset over hyprctl, and starting/stopping it."""

import re
import shutil
import subprocess
import time

# How long one IPC call may take, and how long a (re)started hyprsunset gets to
# answer. The run lock is held meanwhile, so clicks and other syncs wait on this
IPC_TIMEOUT = 3
START_TIMEOUT = 5


def hyprctl(*args, timeout=IPC_TIMEOUT):
    """Output of `hyprctl hyprsunset ARGS`, or None if IPC is unreachable."""
    try:
        r = subprocess.run(["hyprctl", "hyprsunset", *args],
                           capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    out = r.stdout.strip()
    if r.returncode != 0 or out.startswith("Couldn't connect"):
        return None
    return out


def current_temp(timeout=IPC_TIMEOUT):
    """Temperature hyprsunset reports, or None if its IPC is unreachable.

    After `identity` it keeps reporting the previous temperature, so this
    can't tell whether the filter is off — the schedule/override decide that.
    """
    m = re.search(r"\d+", hyprctl("temperature", timeout=timeout) or "")
    return int(m.group()) if m else None


def pid():
    r = subprocess.run(["pgrep", "-x", "hyprsunset"], capture_output=True, text=True)
    pids = r.stdout.split()
    return int(pids[0]) if pids else None


def apply(temp):
    """Set hyprsunset to `temp` kelvin, or identity (off) when None."""
    if temp is None:
        return hyprctl("identity") == "ok"
    return hyprctl("temperature", str(temp)) == "ok"


def start():
    """Start hyprsunset and wait until it answers IPC. Returns False if it
    couldn't be launched or isn't ready within START_TIMEOUT."""
    deadline = time.monotonic() + START_TIMEOUT
    # Start it in its own systemd scope so it outlives whoever launched us
    try:
        if shutil.which("uwsm-app"):
            subprocess.run(["uwsm-app", "-t", "service", "--", "hyprsunset"],
                           check=False, timeout=START_TIMEOUT)
        else:
            subprocess.Popen(["hyprsunset"], start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return False
    while (left := deadline - time.monotonic()) > 0:
        if current_temp(timeout=min(IPC_TIMEOUT, left)) is not None:
            # A fresh hyprsunset applies its profile at the end of boot,
            # clobbering anything set before then
            time.sleep(1)
            return True
        time.sleep(0.1)
    return False


def stop():
    subprocess.run(["pkill", "-x", "hyprsunset"], check=False)
    for _ in range(50):
        if pid() is None:
            break
        time.sleep(0.1)
    time.sleep(0.5)  # let the compositor release the CTM manager


def restart():
    stop()
    return start()
