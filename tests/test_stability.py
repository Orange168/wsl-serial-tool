#!/usr/bin/env python3
"""End-to-end stability tests for wsl-serial.

These tests replace powershell.exe with tests/fake_powershell.py, so they run
without hardware and can simulate the exact failure that caused the v2.0 bug:
the long-lived SerialPort handle being closed while the PowerShell session
itself stays alive.
"""

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOL = os.path.join(ROOT, 'wsl_serial.py')
FAKE_PS = os.path.join(ROOT, 'tests', 'fake_powershell.py')


class ServerStabilityTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='wslserial-test-')
        self.home = os.path.join(self.tmp, 'home')
        self.state = os.path.join(self.tmp, 'state')
        os.makedirs(os.path.join(self.home, '.wsl-serial'))
        os.makedirs(self.state)
        with open(os.path.join(self.home, '.wsl-serial', 'config.ini'),
                  'w') as f:
            f.write('[DEFAULT]\nport = COM99\nbaudrate = 115200\n')
        self.set_mode('ok')
        self.env = os.environ.copy()
        self.env.update({
            'HOME': self.home,
            'WSL_SERIAL_POWERSHELL': FAKE_PS,
            'FAKE_PS_STATE': self.state,
            'WSL_SERIAL_PING_INTERVAL': '0.7',
            'WSL_SERIAL_RECONNECT_BACKOFF': '0.3',
            'WSL_SERIAL_REQUEST_RECONNECT_WAIT': '5',
            'WSL_SERIAL_SERVER_START_TIMEOUT': '10',
            'PYTHONUNBUFFERED': '1',
        })
        self.server = None

    def tearDown(self):
        # Stop only THIS test's server (there may be a real server on COM25
        # running in the normal HOME; a global --server-stop would kill it).
        for pid in self.server_pids():
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
        deadline = time.time() + 5
        while time.time() < deadline and self.server_pids():
            time.sleep(0.1)
        for pid in self.server_pids():
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        sock = os.path.join(self.home, '.wsl-serial', 'wsl-serial.sock')
        try:
            os.unlink(sock)
        except OSError:
            pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ---- helpers ---------------------------------------------------------
    def set_mode(self, mode):
        with open(os.path.join(self.state, 'mode'), 'w') as f:
            f.write(mode)

    def status(self):
        try:
            with open(os.path.join(self.home, '.wsl-serial',
                                   'server.status.json')) as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    def wait_state(self, wanted, timeout=15):
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            last = self.status()
            if last and last.get('state') == wanted:
                return last
            time.sleep(0.15)
        self.fail(f'server did not reach state {wanted!r} (last={last})')

    def wait_log(self, needle, timeout=15):
        path = os.path.join(self.home, '.wsl-serial', 'server.log')
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                with open(path) as f:
                    data = f.read()
            except OSError:
                data = ''
            if needle in data:
                return data
            time.sleep(0.15)
        self.fail(f'log never contained {needle!r}:\n{data}')

    def run_cli(self, *args, timeout=60):
        return subprocess.run([sys.executable, TOOL] + list(args),
                              env=self.env, capture_output=True, text=True,
                              timeout=timeout)

    def start_server(self):
        self.run_cli('--server-start', timeout=30)
        self.wait_state('connected')

    def server_pids(self):
        st = self.status()
        pids = []
        if not st or not st.get('pid'):
            return pids
        pid = st['pid']
        try:
            with open(f'/proc/{pid}/cmdline', 'rb') as f:
                raw = f.read()
        except OSError:
            return pids
        args = [a.decode('utf-8', 'replace') for a in raw.split(b'\0') if a]
        if '--server' in args and any(a.endswith('wsl_serial.py')
                                      for a in args):
            pids.append(pid)
        return pids

    # ---- tests -----------------------------------------------------------
    def test_command_roundtrip(self):
        self.start_server()
        r = self.run_cli('-c', 'ls')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('fake-result', r.stdout)
        self.assertNotIn('[SERIAL_ERROR]', r.stdout)

    def test_closed_port_recovers_and_command_succeeds(self):
        """The reported bug: the port handle closes under a live session.
        The request must recover (or at least never report false success)."""
        self.start_server()
        self.set_mode('drop_once')
        r = self.run_cli('-c', 'ls')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('fake-result', r.stdout)
        self.assertNotIn('[SERIAL_ERROR]', r.stdout)
        st = self.wait_state('connected')
        self.assertGreaterEqual(st.get('reconnects_total') or 0, 1)

    def test_unplugged_port_reports_failure_and_reconnects(self):
        self.start_server()
        self.set_mode('down')
        r = self.run_cli('-c', 'ls')
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('❌', r.stdout)
        self.assertTrue(
            '串口未连接' in r.stdout or '串口连接断开' in r.stdout,
            r.stdout)
        self.assertNotIn('✅ $ ls', r.stdout)

        health = self.run_cli('--server-health', timeout=90)
        self.assertNotEqual(health.returncode, 0, health.stdout)
        self.assertIn('UNHEALTHY', health.stdout)

        # "replug" the device: the server must reconnect on its own
        self.set_mode('ok')
        st = self.wait_state('connected', timeout=20)
        self.assertGreaterEqual(st.get('reconnects_total') or 0, 1)
        r = self.run_cli('-c', 'pwd')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('fake-result', r.stdout)

    def test_idle_closed_port_detected_by_ping(self):
        """A port that silently closes while idle must be detected by the
        health probe (not only when the next command arrives)."""
        self.start_server()
        self.set_mode('close_alive')
        # the supervisor's PING must observe P 0 while the client is idle
        self.wait_log('serial probe failed', timeout=15)
        self.set_mode('ok')
        st = self.wait_state('connected', timeout=20)
        self.assertGreaterEqual(st.get('reconnects_total') or 0, 1)
        r = self.run_cli('-c', 'pwd')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('fake-result', r.stdout)

    def test_unresponsive_server_is_restarted_by_client(self):
        self.start_server()
        for pid in self.server_pids():
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        deadline = time.time() + 5
        while time.time() < deadline and self.server_pids():
            time.sleep(0.1)
        r = self.run_cli('-c', 'ls', timeout=90)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('fake-result', r.stdout)

    def test_local_interactive_keeps_piped_stdin(self):
        """PowerShell subprocesses must not swallow piped interactive input."""
        proc = subprocess.run(
            [sys.executable, TOOL, '-p', 'COM99', '-b', '115200', '-i'],
            env=self.env, input='status\nquit\n', capture_output=True,
            text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn('串口: COM99', proc.stdout)

    def test_reconnect_command(self):
        self.start_server()
        self.set_mode('down')
        self.wait_state('reconnecting', timeout=10)
        self.set_mode('ok')
        # drive the interactive client through its reconnect command
        proc = subprocess.run(
            [sys.executable, TOOL, '-i'],
            env=self.env, input='reconnect\nstatus\nquit\n',
            capture_output=True, text=True, timeout=90)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn('串口已重新连接', proc.stdout)
        self.assertIn('状态', proc.stdout)


if __name__ == '__main__':
    unittest.main(verbosity=2)
