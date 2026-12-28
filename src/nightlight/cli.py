"""Command-line interface.

  nightlight-schedule enable [schedule options] [--json]   # take over hyprsunset.conf
  nightlight-schedule disable [--json]                     # restore it, forget state
  nightlight-schedule status [--json]
  nightlight-schedule set <kelvin|off> [--until next|morning|1h|30m|HH:MM] [--json]
  nightlight-schedule resume [--json]
  nightlight-schedule restart [--json]      # hyprsunset stopped answering IPC
  nightlight-schedule sync [schedule options] [--json]
  nightlight-schedule update [schedule options] [--force]

Schedule options (remembered until changed):
  --evening-temp K  --late-temp K  --late-after MINUTES  --off-time HH:MM
  --extra-steps "HH:MM=K,..."   ("" for none)

Until `enable`, only status and disable do anything: the plugin never touches
hyprsunset.conf or hyprsunset without the user's consent.
"""

import argparse
import contextlib
import fcntl

from . import config, hyprsunset, lifecycle, override, profiles, status

NOT_READY = "hyprsunset did not become ready"
NOT_APPLIED = "hyprsunset didn't accept the temperature; it will be retried"
NOT_ENABLED = "not enabled yet: run `nightlight-schedule enable` or use the bar popup"


def sync(settings):
    """Everything the widget's poll needs. Returns (ok, problem, schedule_failed):
    ok is False when hyprsunset refused a temperature, and schedule_failed is
    True when the old schedule had to stay in place.

    The widget passes its saved extra steps through unvetted, so a bad value
    must not stop the poll: it is reported and the schedule runs without
    extra steps until the setting is fixed."""
    if not lifecycle.enabled():
        return True, None, False
    ok, problems, schedule_failed = True, [], False
    try:
        profiles.parse_steps(settings["extra_steps"])
    except ValueError as e:
        problems.append(f"extraSteps ignored: {e}")
        settings = {**settings, "extra_steps": ""}
    try:
        profiles.update(settings)
    except Exception as e:
        schedule_failed = True
        problems.append(f"couldn't update the schedule: {e}")
    # A failure from here on must still end in a report the widget can show
    try:
        ready = hyprsunset.pid() is not None or hyprsunset.start()
        if not ready:
            problems.append(NOT_READY)
        if not override.enforce() and ready:
            ok = False
            problems.append(NOT_APPLIED)
    except Exception as e:
        problems.append(str(e))
    return ok, "; ".join(problems) or None, schedule_failed


@contextlib.contextmanager
def exclusive():
    """Hold the run lock. Every bar shows its own copy of the widget (one per
    monitor), each polling `sync` on its own timer. Two runs that (re)start
    hyprsunset together start two of them: the second fails with "A CTM
    manager is already running" and exits, and the survivor stops answering
    IPC, so the popup reports hyprsunset as not responding."""
    config.LOCK.parent.mkdir(parents=True, exist_ok=True)
    with open(config.LOCK, "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def hhmm(value):
    if not config.is_hhmm(value):
        raise argparse.ArgumentTypeError("expected HH:MM")
    h, m = value.split(":")
    return f"{int(h):02d}:{int(m):02d}"


def steps(value):
    """Strict parse for explicit CLI input; sync validates for itself."""
    try:
        return profiles.format_steps(profiles.parse_steps(value))
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e))


def parser():
    p = argparse.ArgumentParser(prog="nightlight-schedule",
                                description="hyprsunset sunset schedule and overrides")
    sub = p.add_subparsers(dest="cmd", required=True)

    schedule_opts = argparse.ArgumentParser(add_help=False)
    schedule_opts.add_argument("--evening-temp", dest="evening_temp", type=int)
    schedule_opts.add_argument("--late-temp", dest="late_temp", type=int)
    schedule_opts.add_argument("--late-after", dest="late_after", type=int,
                               help="minutes after sunset to switch to the late temperature; 0 disables")
    schedule_opts.add_argument("--off-time", dest="off_time", type=hhmm)
    steps_help = "fixed-time night steps, e.g. 00:00=1600,05:00=2700"

    en = sub.add_parser("enable", parents=[schedule_opts],
                        help="back up hyprsunset.conf and manage it from now on")
    en.add_argument("--json", action="store_true")
    en.add_argument("--extra-steps", dest="extra_steps", type=steps, help=steps_help)
    up = sub.add_parser("update", parents=[schedule_opts], help="regenerate today's profiles")
    up.add_argument("--force", action="store_true")
    up.add_argument("--extra-steps", dest="extra_steps", type=steps, help=steps_help)
    sy = sub.add_parser("sync", parents=[schedule_opts],
                        help="keep hyprsunset, profiles and override current")
    sy.add_argument("--json", action="store_true")
    # sync takes the widget's setting as typed: validated in sync(), not here
    sy.add_argument("--extra-steps", dest="extra_steps", help=steps_help)
    for name in ("status", "resume", "restart", "disable"):
        sub.add_parser(name).add_argument("--json", action="store_true")
    sp = sub.add_parser("set", help="override the temperature")
    sp.add_argument("value", help="kelvin, or 'off'")
    sp.add_argument("--until", default="next",
                    help="next (profile switch, default), morning, 1h, 30m or HH:MM")
    sp.add_argument("--json", action="store_true")
    return p


def main(argv=None):
    p = parser()
    args = p.parse_args(argv)
    if args.cmd == "status":
        # Read-only: never waits behind a sync, never creates the lock file
        return run(p, args)
    with exclusive():
        return run(p, args)


def run(p, args):
    if args.cmd == "disable":
        message = lifecycle.disable()
        if args.json:
            status.print_report(True)
        else:
            print(f"night light disabled: {message}")
        return 0

    if args.cmd not in ("status", "enable", "sync") and not lifecycle.enabled():
        p.exit(1, f"nightlight-schedule: {NOT_ENABLED}\n")

    if args.cmd == "update":
        try:
            changed = profiles.update(profiles.resolve_settings(args), force=args.force)
        except (RuntimeError, ValueError) as e:
            p.exit(1, f"nightlight-schedule: {e}\n")
        if changed:
            print("profiles updated")
            override.enforce()
        status.print_report(False)
        return 0

    ok, problem = True, None
    schedule_failed = None  # only sync and enable find out
    try:
        if args.cmd == "set":
            if args.value != "off" and not args.value.isdigit():
                p.error("value must be kelvin or 'off'")
            try:
                ok = override.set_temperature(args.value, args.until)
            except ValueError as e:
                p.error(str(e))
        elif args.cmd == "resume":
            ok = override.resume()
        elif args.cmd == "restart":
            ok = hyprsunset.restart()
            if not ok:
                problem = NOT_READY
            ok = override.enforce() and ok
        elif args.cmd == "enable":
            lifecycle.enable(profiles.resolve_settings(args))
            schedule_failed = False
        elif args.cmd == "sync":
            ok, problem, schedule_failed = sync(profiles.resolve_settings(args))
    except Exception as e:
        ok, problem = args.cmd in ("enable", "sync"), str(e)
    # Nonzero with a report means the screen isn't where it was asked to be
    if not ok:
        problem = problem or NOT_APPLIED

    status.print_report(args.json, problem, schedule_failed)
    return 0 if ok else 1
