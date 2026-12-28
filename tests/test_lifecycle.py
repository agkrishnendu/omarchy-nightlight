import contextlib
import fcntl
import io
import json
import unittest
from unittest import mock

import helpers
from helpers import quiet
from nightlight import cli, config, lifecycle, override, sun

USER_CONF = "# my own config\nprofile {\n    time = 20:00\n    temperature = 4000\n}\n"


def run_cli(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = cli.main(list(argv))
    return code, out.getvalue()


class BeforeConsent(helpers.SandboxTest):
    def setUp(self):
        super().setUp()
        self.write_conf(USER_CONF)

    def test_sync_leaves_everything_alone(self):
        self.hyprsunset_pid = None
        code, out = run_cli("sync", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(config.CONF.read_text(), USER_CONF)
        self.assertFalse(config.CONF_BACKUP.exists())
        self.start.assert_not_called()
        report = json.loads(out)
        self.assertFalse(report["enabled"])
        self.assertEqual(report["profiles"], [])

    def test_status_does_not_present_the_users_file_as_our_schedule(self):
        _, out = run_cli("status", "--json")
        report = json.loads(out)
        self.assertFalse(report["night"])
        self.assertIsNone(report["next"])

    def test_overrides_are_refused(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            run_cli("set", "2700")
        self.assertEqual(self.applied, [])


class Enable(helpers.SandboxTest):
    def test_backs_up_then_takes_over(self):
        self.write_conf(USER_CONF)
        self.hyprsunset_pid = None
        lifecycle.enable(dict(config.DEFAULTS))
        self.assertEqual(config.CONF_BACKUP.read_text(), USER_CONF)
        self.assertTrue(lifecycle.enabled())
        self.start.assert_called_once()

    def test_without_existing_config(self):
        lifecycle.enable(dict(config.DEFAULTS))
        self.assertTrue(lifecycle.enabled())
        self.assertFalse(config.CONF_BACKUP.exists())

    def test_keeps_the_first_backup_and_a_later_foreign_file(self):
        self.write_conf(USER_CONF)
        config.CONF_BACKUP.write_text("# original\n")
        lifecycle.enable(dict(config.DEFAULTS))
        self.assertEqual(config.CONF_BACKUP.read_text(), "# original\n")
        extra = list(config.CONF_BACKUP.parent.glob(config.CONF_BACKUP.name + ".*"))
        self.assertEqual([p.read_text() for p in extra], [USER_CONF])

    def test_failure_puts_the_users_file_back(self):
        self.write_conf(USER_CONF)
        with mock.patch.object(sun, "location", side_effect=RuntimeError("no location")):
            with self.assertRaises(RuntimeError):
                lifecycle.enable(dict(config.DEFAULTS))
        self.assertEqual(config.CONF.read_text(), USER_CONF)
        self.assertFalse(config.CONF_BACKUP.exists())
        self.assertFalse(lifecycle.enabled())

    def test_cli_reports_a_failed_enable(self):
        with mock.patch.object(sun, "location", side_effect=RuntimeError("no location")):
            _, out = run_cli("enable", "--json")
        report = json.loads(out)
        self.assertFalse(report["enabled"])
        self.assertEqual(report["problem"], "no location")


class WidgetSync(helpers.SandboxTest):
    """The widget passes extraSteps through as typed; a bad value must still
    produce a normal report, and the rest of the sync must run."""

    def setUp(self):
        super().setUp()
        lifecycle.enable(dict(config.DEFAULTS))

    def check_bad_steps(self, value):
        self.hyprsunset_pid = None
        self.start.reset_mock()
        code, out = run_cli("sync", "--json", "--extra-steps", value)
        self.assertEqual(code, 0)
        report = json.loads(out)
        self.assertTrue(report["enabled"])
        self.assertIn("extraSteps ignored", report["problem"])
        conf = config.CONF.read_text()
        self.assertTrue(all(k not in conf for k in ("1600", "1700", "99999")))
        self.start.assert_called_once()

    def test_out_of_range_step_is_reported_not_fatal(self):
        self.check_bad_steps("00:00=99999")

    def test_duplicate_minute_is_reported_not_fatal(self):
        self.check_bad_steps("00:00=1600,0:00=1700")

    def test_good_steps_still_apply_without_a_problem(self):
        _, out = run_cli("sync", "--json", "--extra-steps", "00:00=1600")
        self.assertIsNone(json.loads(out)["problem"])

    def test_enable_and_update_accept_the_widget_shaped_option(self):
        for cmd in ("enable", "update"):
            for value in ("", "00:00=1600, 05:00=2700"):
                code, _ = run_cli(cmd, "--extra-steps", value, "--json" if cmd == "enable" else "--force")
                self.assertEqual(code, 0)

    def test_enable_rejects_invalid_steps(self):
        for cmd in ("enable", "update"):
            with quiet(), self.assertRaises(SystemExit):
                run_cli(cmd, "--extra-steps", "00:00=99999")

    def test_explicit_cli_input_stays_strict(self):
        with quiet(), self.assertRaises(SystemExit):
            run_cli("update", "--extra-steps", "00:00=99999")


class Disable(helpers.SandboxTest):
    def test_restores_backup_and_forgets_state(self):
        self.write_conf(USER_CONF)
        lifecycle.enable(dict(config.DEFAULTS))
        config.write_json(config.OVERRIDE, {"temperature": 2700})
        lifecycle.disable()
        self.assertEqual(config.CONF.read_text(), USER_CONF)
        self.assertFalse(config.CONF_BACKUP.exists())
        self.assertFalse(config.OVERRIDE.exists())
        self.assertFalse(config.SCHEDULE_STATE.exists())
        self.assertFalse(lifecycle.enabled())
        self.restart.assert_called()
        self.stop.assert_not_called()

    def test_without_backup_removes_ours_and_stops_hyprsunset(self):
        lifecycle.enable(dict(config.DEFAULTS))
        lifecycle.disable()
        self.assertFalse(config.CONF.exists())
        self.stop.assert_called_once()

    def test_never_touches_a_foreign_config(self):
        self.write_conf(USER_CONF)
        config.CONF_BACKUP.write_text("# stale backup\n")
        lifecycle.disable()
        self.assertEqual(config.CONF.read_text(), USER_CONF)
        self.assertEqual(config.CONF_BACKUP.read_text(), "# stale backup\n")
        self.stop.assert_not_called()
        self.restart.assert_not_called()



class RunLock(helpers.SandboxTest):
    """Each monitor's bar runs its own widget, so syncs must not overlap."""

    def lock_is_free(self):
        with open(config.LOCK, "a") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
            fcntl.flock(f, fcntl.LOCK_UN)
            return True

    def test_mutating_commands_hold_the_lock(self):
        seen = []
        with mock.patch.object(cli, "sync", side_effect=lambda s: (seen.append(self.lock_is_free()), None, False)):
            run_cli("sync", "--json")
        self.assertEqual(seen, [False])
        self.assertTrue(self.lock_is_free())

    def test_status_never_takes_the_lock(self):
        run_cli("status", "--json")
        self.assertFalse(config.LOCK.exists())

    def test_status_leaves_malformed_override_state_untouched(self):
        lifecycle.enable(dict(config.DEFAULTS))
        config.write_text(config.OVERRIDE, "not json at all")
        with quiet():
            run_cli("status", "--json")
        self.assertEqual(config.OVERRIDE.read_text(), "not json at all")
        self.assertFalse(config.OVERRIDE.with_name(config.OVERRIDE.name + ".bad").exists())
        self.assertFalse(config.PENDING_RESTORE.exists())
        self.assertFalse(config.LOCK.exists())

class Failures(helpers.SandboxTest):
    """Every --json command ends in a report, whatever went wrong."""

    def setUp(self):
        super().setUp()
        lifecycle.enable(dict(config.DEFAULTS))

    def report(self, *argv):
        code, out = run_cli(*argv, "--json")
        return code, json.loads(out)["problem"]

    def test_sync_reports_a_hyprsunset_that_never_starts(self):
        self.hyprsunset_pid = None
        self.start.return_value = False
        self.assertEqual(self.report("sync"), (0, cli.NOT_READY))

    def test_restart_fails_when_hyprsunset_never_gets_ready(self):
        self.restart.return_value = False
        self.assertEqual(self.report("restart"), (1, cli.NOT_READY))

    def test_sync_reports_an_unexpected_error(self):
        with mock.patch.object(override, "enforce", side_effect=OSError("disk full")):
            self.assertEqual(self.report("sync"), (0, "disk full"))

    def test_a_refused_write_is_a_failure_even_when_reads_work(self):
        self.hyprsunset_temp = 4000
        self.apply_fails = True
        for argv in (("set", "2700"), ("sync",), ("resume",), ("sync",)):
            with self.subTest(argv=argv):
                code, out = run_cli(*argv, "--json")
                report = json.loads(out)
                self.assertEqual((code, report["ok"], report["problem"]),
                                 (1, True, cli.NOT_APPLIED))
        self.apply_fails = False
        self.assertEqual(self.report("sync"), (0, None))

    def test_a_refused_override_recovers_on_the_next_sync(self):
        self.apply_fails = True
        run_cli("set", "2700", "--json")
        self.apply_fails = False
        self.assertEqual(self.report("sync"), (0, None))
        self.assertEqual(self.applied[-1], 2700)

    def test_out_of_range_settings_are_refused_before_any_lookup(self):
        before = config.CONF.read_text()
        for option, value in (("--evening-temp", "1500"), ("--late-after", "601")):
            with self.subTest(option=option), mock.patch.object(sun, "location") as location:
                _, problem = self.report("sync", option, value)
                self.assertIn(f"{value}: expected", problem)
                location.assert_not_called()
        self.assertEqual(config.CONF.read_text(), before)

    def test_a_failed_schedule_update_is_flagged_until_corrected(self):
        def flag(*argv):
            code, out = run_cli(*argv, "--json")
            report = json.loads(out)
            self.assertEqual((code, report["ok"]), (0, True))
            return report["scheduleFailed"], report["problem"]

        failed, problem = flag("sync", "--late-after", "601")
        self.assertTrue(failed)
        self.assertIn("couldn't update the schedule", problem)
        # An override doesn't try an update, so it must not clear the warning
        self.assertEqual(flag("set", "2700"), (None, None))
        self.assertEqual(flag("sync", "--late-after", "600"), (False, None))

    def test_ignored_extra_steps_do_not_hide_a_failed_update(self):
        _, problem = self.report("sync", "--extra-steps", "bad", "--late-after", "601")
        self.assertIn("extraSteps ignored", problem)
        self.assertIn("couldn't update the schedule", problem)

    def test_an_action_reports_an_unexpected_error(self):
        with mock.patch.object(override, "resume", side_effect=OSError("disk full")):
            self.assertEqual(self.report("resume"), (1, "disk full"))


if __name__ == "__main__":
    unittest.main()
