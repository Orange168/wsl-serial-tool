#!/usr/bin/env python3
"""Tests for the Linux-like interactive UX (prompt, shortcuts, init,
resize, Ctrl-C interrupt)."""

import contextlib
import io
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

sys.path.insert(0, ROOT)
import wsl_serial  # noqa: E402


def bare_tool():
    """A WSLSerial instance without touching config/temp files."""
    t = object.__new__(wsl_serial.WSLSerial)
    t.device_prompt = None
    t.device_cwd = None
    t.prompt_style = 'device'
    t.color_enabled = False
    t.shell_init = True
    t.term_rows = 24
    t.term_cols = 80
    t.serial_state = 'disconnected'
    t._completion_menu_key = None
    t._completion_menu_page = 0
    t._current_prompt = 'serial> '
    t._current_display_prompt = 'serial> '
    t.saved_commands_file = None
    return t


class PromptUnitTest(unittest.TestCase):
    def test_prompt_formats(self):
        t = bare_tool()
        cases = [
            ('out\r\nconsole:/proc $ ', ('console:/proc $', '/proc')),
            ('out\r\n130|console:/data $ ', ('130|console:/data $', '/data')),
            ('out\r\nroot@host:/tmp# ', ('root@host:/tmp#', '/tmp')),
        ]
        for raw, expected in cases:
            self.assertEqual(t._extract_prompt(raw), expected)
        self.assertEqual(t._extract_prompt('just output\r\n'), (None, None))

    def test_render_prompt_plain_and_color(self):
        t = bare_tool()
        self.assertEqual(t._render_prompt('console:/proc $'),
                         'console:/proc $ ')
        t.color_enabled = True
        colored = t._render_prompt('console:/proc $')
        self.assertIn('\x1b[1;34m', colored)   # path
        self.assertIn('\x1b[32m', colored)     # user prompt
        t.prompt_style = 'simple'
        self.assertEqual(t._render_prompt('console:/proc $'), 'serial> ')

    def test_ctrl_c_echo_line_is_removed(self):
        raw = '^C\r\noutput\r\nmarker\r\nconsole:/data $ '
        clean = wsl_serial.WSLSerial._clean_response(raw, 'cmd', 'marker')
        self.assertEqual(clean, 'output')

    def test_long_command_echo_redraw_is_removed(self):
        cmd = 'echo ' + 'A' * 150 + '; pwd'
        redraw = ('echo ' + 'A' * 56 + '\r' + 'A' * 45 +
                  ' ' * 25 + '<' + '\b' * 26 + 'A' * 25 +
                  '; pwd\r\r\n')
        raw = (redraw + 'A' * 150 + '\r\nmarker\r\n'
               'console:/data $ ')
        clean = wsl_serial.WSLSerial._clean_response(raw, cmd, 'marker')
        self.assertEqual(clean, 'A' * 150)

    def test_shortcuts_and_color_rewrite(self):
        t = bare_tool()
        self.assertEqual(t._expand_local_command('ll /proc'), 'ls -l /proc')
        self.assertEqual(t._expand_local_command('la'), 'ls -a')
        self.assertEqual(t._expand_local_command('l'), 'ls -CF')
        self.assertEqual(t._expand_local_command('..'), 'cd ..')
        self.assertEqual(t._expand_local_command('...'), 'cd ../..')
        self.assertEqual(t._prepare_interactive_command('ll /proc'),
                         'ls -l /proc')
        t.color_enabled = True
        self.assertEqual(t._prepare_interactive_command('ll /proc'),
                         'ls --color=always -l /proc')
        self.assertEqual(t._prepare_interactive_command('ls | grep x'),
                         'ls | grep x')

    def test_history_roundtrip(self):
        if not wsl_serial.READLINE:
            self.skipTest('readline unavailable')
        tmp = tempfile.mkdtemp()
        try:
            t = bare_tool()
            t.history_file = os.path.join(tmp, 'history')
            wsl_serial.readline.clear_history()
            wsl_serial.readline.add_history('one')
            wsl_serial.readline.add_history('two')
            t._save_history()
            wsl_serial.readline.clear_history()
            t._load_history()
            self.assertEqual(wsl_serial.readline.get_history_item(1), 'one')
            self.assertEqual(wsl_serial.readline.get_history_item(2), 'two')
        finally:
            wsl_serial.readline.clear_history()
            shutil.rmtree(tmp, ignore_errors=True)


class OutputFormatUnitTest(unittest.TestCase):
    def test_logcat_and_kernel_colors(self):
        t = bare_tool()
        t.color_enabled = True
        text = (
            '11-06 11:48:38.340   401   410 I system_server: ok\n'
            '11-06 11:48:39.340   401   410 E AndroidRuntime: boom\n'
            '[  123.456] kernel panic - not syncing\n'
            'plain output\n'
        )
        out = t._format_output(text)
        self.assertIn('\x1b[1;31mE\x1b[0m', out)
        self.assertIn('\x1b[1;31mkernel panic', out)
        self.assertIn('plain output', out)
        t.color_enabled = False
        self.assertEqual(t._format_output(text), text)

    def test_streaming_detection(self):
        t = bare_tool()
        self.assertEqual(t._is_streaming_command('logcat')[0], True)
        self.assertEqual(t._is_streaming_command('logcat -v time')[0], True)
        self.assertEqual(t._is_streaming_command('logcat -d')[0], False)
        self.assertEqual(t._is_streaming_command('logcat -t 100')[0], False)
        self.assertEqual(t._is_streaming_command('dmesg')[0], False)
        self.assertEqual(t._is_streaming_command('dmesg -w')[0], True)
        self.assertEqual(t._is_streaming_command('tail -f /x')[0], True)
        is_stream, cmd = t._is_streaming_command('stream mycmd arg')
        self.assertTrue(is_stream)
        self.assertEqual(cmd, 'mycmd arg')


class SavedCommandsUnitTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.t = bare_tool()
        self.t.saved_commands_file = os.path.join(self.tmp, 'saved.json')

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def handle(self, line, last=None):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            result = self.t._handle_save_command(line, last)
        return result, buf.getvalue()

    def test_save_list_run_delete(self):
        (handled, run), out = self.handle('save "echo hi"')
        self.assertTrue(handled)
        self.assertIsNone(run)
        self.assertIn('已保存 #1', out)
        _, listing = self.handle('save list')
        self.assertIn('1  echo hi', listing)
        (handled, run), out = self.handle('save run 1')
        self.assertTrue(handled)
        self.assertEqual(run, 'echo hi')
        _, out = self.handle('save del 1')
        self.assertIn('已删除 #1', out)
        _, listing = self.handle('save list')
        self.assertIn('(no saved commands)', listing)

    def test_save_last_and_empty_quotes(self):
        (handled, run), out = self.handle('save', last='pwd')
        self.assertTrue(handled)
        self.assertIn('已保存 #1', out)
        _, listing = self.handle('save list')
        self.assertIn('1  pwd', listing)
        (handled, run), out = self.handle('save ""', last='uptime')
        self.assertIn('已保存 #2', out)
        _, listing = self.handle('save list')
        self.assertIn('2  uptime', listing)

    def test_save_clear_and_help(self):
        self.handle('save "one"')
        self.handle('save "two"')
        _, out = self.handle('save clear')
        self.assertIn('cleared 2', out)
        _, listing = self.handle('save list')
        self.assertIn('(no saved commands)', listing)
        _, out = self.handle('save -h')
        self.assertIn('Saved commands', out)


class CompletionUnitTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.t = bare_tool()
        self.t.saved_commands_file = os.path.join(self.tmp, 'saved.json')

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    @staticmethod
    def fetch(table):
        def _fetch(cmd):
            for key, value in table.items():
                if key in cmd:
                    return value
            return ''
        return _fetch

    def test_redirection_paths(self):
        fetch = self.fetch({'/dev/': '/dev/null\n/dev/tty\n/other\n'})
        cands = self.t._completion_candidates('echo 1 > /dev/', '/dev/', fetch)
        self.assertIn('/dev/null', cands)
        self.assertIn('/dev/tty', cands)
        self.assertNotIn('/other', cands)
        cands = self.t._completion_candidates('echo 1 >/dev/', '>/dev/', fetch)
        self.assertIn('>/dev/null', cands)
        cands = self.t._completion_candidates('echo 1 2>/dev/', '2>/dev/', fetch)
        self.assertIn('2>/dev/null', cands)

    def test_relative_redirect_and_command_names(self):
        fetch = self.fetch({'fo': 'foobar\n'})
        cands = self.t._completion_candidates('echo 1 > fo', 'fo', fetch)
        self.assertIn('foobar', cands)
        cands = self.t._completion_candidates('ec', 'ec', fetch)
        self.assertIn('echo ', cands)

    def test_completion_menu_pages(self):
        self.t._current_display_prompt = 'serial> '
        cands = [f'/dev/item{i}' for i in range(45)]
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.t._show_completion_menu('cmd /dev/i', cands)
        out = buf.getvalue()
        self.assertIn('45 个候选（第 1/3 页）', out)
        self.assertIn('/dev/item0', out)
        self.assertIn('/dev/item19', out)
        self.assertNotIn('/dev/item20', out)
        self.assertIn('more ...', out)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.t._show_completion_menu('cmd /dev/i', cands)
        self.assertIn('第 2/3 页', buf.getvalue())

    def test_save_completion(self):
        self.t._write_saved_commands(['one', 'two'])
        cands = self.t._completion_candidates('save r', 'r', None)
        self.assertIn('run', cands)
        cands = self.t._completion_candidates('save run ', '', None)
        self.assertEqual(cands, ['1', '2'])


class InitScriptUnitTest(unittest.TestCase):
    def test_resident_script_has_init_and_interrupt(self):
        script = wsl_serial.WSLSerial.RESIDENT_PS
        self.assertIn('stty rows %ROWS% cols %COLS%', script)
        self.assertIn('stty -echo', script)
        self.assertIn('alias ll=', script)
        self.assertIn('__WSLINT__', script)
        self.assertIn('__WSLRESTORE__', script)
        self.assertIn('ReadLineAsync', script)


class InteractiveIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='wslserial-ux-')
        self.home = os.path.join(self.tmp, 'home')
        self.state = os.path.join(self.tmp, 'state')
        os.makedirs(os.path.join(self.home, '.wsl-serial'))
        os.makedirs(self.state)
        with open(os.path.join(self.home, '.wsl-serial', 'config.ini'),
                  'w') as f:
            f.write('[DEFAULT]\nport = COM99\nbaudrate = 115200\n')
        with open(os.path.join(self.state, 'mode'), 'w') as f:
            f.write('ok')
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

    def tearDown(self):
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
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ---- helpers ---------------------------------------------------------
    def status(self):
        try:
            with open(os.path.join(self.home, '.wsl-serial',
                                   'server.status.json')) as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    def wait_state(self, wanted='connected', timeout=15):
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            last = self.status()
            if last and last.get('state') == wanted:
                return last
            time.sleep(0.15)
        self.fail(f'state {wanted!r} not reached (last={last})')

    def start_server(self):
        self.run_cli('--server-start')
        return self.wait_state('connected')

    def run_cli(self, *args, timeout=60):
        return subprocess.run([sys.executable, TOOL] + list(args),
                              env=self.env, capture_output=True, text=True,
                              timeout=timeout)

    def run_py(self, code, timeout=30):
        return subprocess.run([sys.executable, '-c', code], env=self.env,
                              capture_output=True, text=True, timeout=timeout)

    def server_pids(self):
        st = self.status()
        if not st or not st.get('pid'):
            return []
        pid = st['pid']
        try:
            with open(f'/proc/{pid}/cmdline', 'rb') as f:
                raw = f.read()
        except OSError:
            return []
        args = [a.decode('utf-8', 'replace') for a in raw.split(b'\0') if a]
        return [pid] if '--server' in args else []

    # ---- tests -----------------------------------------------------------
    def test_init_script_contains_device_setup(self):
        self.start_server()
        with open(os.path.join(self.state, 'resident_script.txt')) as f:
            script = f.read()
        self.assertIn('stty rows 24 cols 80', script)
        self.assertIn('stty -echo', script)
        self.assertIn("alias ll='ls -l'", script)
        self.assertIn('ReadLineAsync', script)

    def test_no_shell_init_disables_device_setup(self):
        self.env['WSL_SERIAL_SHELL_INIT'] = '0'
        self.run_cli('--server-start')
        self.wait_state('connected')
        with open(os.path.join(self.state, 'resident_script.txt')) as f:
            script = f.read()
        self.assertIn('if (0 -eq 1', script)
        st = self.status()
        self.assertFalse(st.get('shell_init'))

    def test_prompt_metadata_in_results(self):
        self.start_server()
        r = self.run_cli('-c', 'pwd', '--json')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        data = json.loads(r.stdout)
        result = data['results'][0]
        self.assertEqual(result['prompt'], 'console:/fake $')
        self.assertEqual(result['cwd'], '/fake')

    def test_cd_updates_prompt(self):
        self.start_server()
        r = self.run_cli('-c', 'cd /data', '-c', 'pwd', '--json')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        data = json.loads(r.stdout)
        self.assertEqual(data['results'][-1]['cwd'], '/data')
        self.assertIn('/data', data['results'][-1]['prompt'])

    def test_resize_updates_status_and_device(self):
        self.start_server()
        code = (
            'import wsl_serial\n'
            "r = wsl_serial._server_request(['__WSLSERVER_RESIZE__'],"
            " timeout=5, extra={'rows': 40, 'cols': 120})\n"
            'print(bool(r))\n'
        )
        r = self.run_py(code)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('True', r.stdout)
        st = self.wait_state('connected')
        self.assertEqual((st['term_rows'], st['term_cols']), (40, 120))
        with open(os.path.join(self.state, 'term_size.txt')) as f:
            self.assertIn('stty rows 40 cols 120', f.read())

    def test_interrupt_during_command(self):
        self.start_server()
        code = (
            'import json, threading, time, wsl_serial\n'
            'out = {}\n'
            'def run():\n'
            "    out['cmd'] = wsl_serial._server_request(['sleep 30'],"
            ' timeout=20)\n'
            't = threading.Thread(target=run)\n'
            't.start()\n'
            'time.sleep(1.0)\n'
            "out['int'] = wsl_serial._server_request("
            "['__WSLSERVER_INTERRUPT__'], timeout=5)\n"
            't.join(15)\n'
            'print(json.dumps(out))\n'
        )
        t0 = time.time()
        r = self.run_py(code, timeout=30)
        elapsed = time.time() - t0
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        data = json.loads(r.stdout)
        self.assertTrue(data['int']['results'][0]['ok'])
        self.assertTrue(data['cmd']['results'][0]['ok'])
        self.assertIn('interrupted', data['cmd']['results'][0]['output'])
        self.assertLess(elapsed, 15)

    def test_streaming_logcat_roundtrip(self):
        self.start_server()
        code = (
            'import json, threading, time, wsl_serial\n'
            'chunks = []\n'
            'res = {}\n'
            'def run():\n'
            "    res['done'] = wsl_serial._client_stream('logcat', chunks.append)\n"
            't = threading.Thread(target=run)\n'
            't.start()\n'
            'time.sleep(0.8)\n'
            "wsl_serial._server_request(['__WSLSERVER_INTERRUPT__'], timeout=3)\n"
            't.join(12)\n'
            "print(json.dumps({'chunks': ''.join(chunks),"
            " 'done': bool(res.get('done'))}))\n"
        )
        t0 = time.time()
        r = self.run_py(code, timeout=30)
        elapsed = time.time() - t0
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        data = json.loads(r.stdout)
        self.assertTrue(data['done'])
        self.assertIn('fake streaming log line', data['chunks'])
        self.assertIn('AndroidRuntime', data['chunks'])
        self.assertLess(elapsed, 10)

    def test_save_and_run_command(self):
        self.start_server()
        proc = subprocess.run(
            [sys.executable, TOOL, '-i'], env=self.env,
            input='save "echo saved-one"\nsave list\nsave run 1\nquit\n',
            capture_output=True, text=True, timeout=90)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn('已保存 #1', proc.stdout)
        self.assertIn('1  echo saved-one', proc.stdout)
        self.assertIn('saved-one', proc.stdout)

    def test_local_save_and_run(self):
        proc = subprocess.run(
            [sys.executable, TOOL, '-p', 'COM99', '-b', '115200', '-i'],
            env=self.env,
            input='save "echo local-one"\nsave run 1\nquit\n',
            capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn('已保存 #1', proc.stdout)
        self.assertIn('local-one', proc.stdout)

    def test_stop_restores_echo(self):
        self.start_server()
        self.run_cli('--server-stop')
        deadline = time.time() + 5
        path = os.path.join(self.state, 'echo_restored.txt')
        while time.time() < deadline and not os.path.exists(path):
            time.sleep(0.1)
        self.assertTrue(os.path.exists(path))


if __name__ == '__main__':
    unittest.main(verbosity=2)
