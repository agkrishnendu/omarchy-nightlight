"""Starting hyprsunset: one deadline, and a result the caller can act on.
subprocess and the clock are faked, so nothing is ever launched."""

import subprocess
import unittest
from unittest import mock

import helpers  # noqa: F401  (puts src/ on sys.path)
from nightlight import hyprsunset


class Start(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.probes = []
        self.answers_after = None  # seconds until IPC answers; None for never
        self.probe_takes = 0.0  # a hung hyprsunset makes each probe time out
        for target, name, fake in (
            (hyprsunset.subprocess, "run", self.run_fake),
            (hyprsunset.subprocess, "Popen", mock.Mock()),
            (hyprsunset.shutil, "which", lambda _: None),
            (hyprsunset.time, "monotonic", lambda: self.now),
            (hyprsunset.time, "sleep", self.sleep),
        ):
            patcher = mock.patch.object(target, name, fake)
            patcher.start()
            self.addCleanup(patcher.stop)

    def sleep(self, seconds):
        self.now += seconds

    def run_fake(self, cmd, timeout=None, **_):
        if cmd[0] != "hyprctl":
            return subprocess.CompletedProcess(cmd, 0, "", "")
        self.probes.append(timeout)
        if self.probe_takes:
            self.now += min(self.probe_takes, timeout)
            if self.probe_takes > timeout:
                raise subprocess.TimeoutExpired(cmd, timeout)
        ready = self.answers_after is not None and self.now >= self.answers_after
        return subprocess.CompletedProcess(cmd, 0 if ready else 1, "3400" if ready else "", "")

    def test_ready(self):
        self.answers_after = 0.3
        self.assertTrue(hyprsunset.start())

    def test_never_ready_gives_up_at_the_deadline(self):
        self.assertFalse(hyprsunset.start())
        self.assertLess(self.now, hyprsunset.START_TIMEOUT + 0.2)

    def test_hung_probes_share_the_deadline(self):
        self.probe_takes = 60
        self.assertFalse(hyprsunset.start())
        self.assertLess(self.now, hyprsunset.START_TIMEOUT + 0.2)
        self.assertTrue(all(t <= hyprsunset.IPC_TIMEOUT for t in self.probes))

    def test_launch_failure(self):
        hyprsunset.subprocess.Popen.side_effect = FileNotFoundError("hyprsunset")
        self.assertFalse(hyprsunset.start())
        self.assertEqual(self.probes, [])


if __name__ == "__main__":
    unittest.main()
