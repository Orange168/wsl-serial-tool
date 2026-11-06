#!/usr/bin/env python3
"""A tiny fake powershell.exe used by the test suite.

It implements just enough of the scripts wsl_serial.py generates:
  * port detection (GetPortNames)
  * test_connection (SUCCESS / PORT_BUSY / PORT_NOT_FOUND)
  * one-shot command execution
  * the long-lived resident session protocol (E READY, P 0/1, R <b64>,
    E CLOSED, E OPEN_FAIL, __WSLINT__, __WSLRESTORE__)

The simulated device state lives in $FAKE_PS_STATE:
  mode                 ok | drop_once | close_alive | down | busy | missing
  cwd                  simulated device working directory
  resident_script.txt  the script passed to the resident session
  term_size.txt        last `stty rows R cols C`
  echo_restored.txt    created when __WSLRESTORE__ / QUIT restores echo
"""

import base64
import os
import posixpath
import select
import sys
import time

STATE_DIR = os.environ.get('FAKE_PS_STATE', '/tmp/fake-ps-state')
_BUF = b''


def mode() -> str:
    try:
        with open(os.path.join(STATE_DIR, 'mode'), 'r') as f:
            return f.read().strip() or 'ok'
    except OSError:
        return 'ok'


def mark(name: str, content: str = '1') -> None:
    try:
        with open(os.path.join(STATE_DIR, name), 'w') as f:
            f.write(content)
    except OSError:
        pass


def was_marked(name: str) -> bool:
    return os.path.exists(os.path.join(STATE_DIR, name))


def get_cwd() -> str:
    try:
        with open(os.path.join(STATE_DIR, 'cwd'), 'r') as f:
            return f.read().strip() or '/fake'
    except OSError:
        return '/fake'


def set_cwd(path: str) -> None:
    mark('cwd', path)


def b64(text: str) -> str:
    return base64.b64encode(text.encode('utf-8')).decode('ascii')


def emit_closed(msg: str = '端口被关闭。') -> None:
    print('E CLOSED ' + b64(msg), flush=True)


def prompt() -> str:
    return f'console:{get_cwd()} $ '


def read_line(timeout=None):
    """Read one line from stdin, optionally waiting up to `timeout` seconds.
    Uses os.read + select so lines buffered by TextIOWrapper do not hide
    from the timeout."""
    global _BUF
    deadline = None if timeout is None else time.time() + timeout
    while True:
        if b'\n' in _BUF:
            line, _BUF = _BUF.split(b'\n', 1)
            return line.decode('utf-8', 'replace').rstrip('\r')
        wait = None if deadline is None else max(0.0, deadline - time.time())
        if wait is not None and wait <= 0:
            return None
        try:
            r, _, _ = select.select([0], [], [], wait)
        except Exception:
            return None
        if not r:
            return None
        data = os.read(0, 4096)
        if not data:
            return None
        _BUF += data


def resident(script: str) -> int:
    mark('resident_script.txt', script)
    m = mode()
    if m == 'busy':
        print('E OPEN_FAIL Access to the port is denied.', flush=True)
        return 1
    if m in ('down', 'missing'):
        print("E OPEN_FAIL The port 'COM99' does not exist.", flush=True)
        return 1
    print('E READY', flush=True)

    while True:
        line = read_line(None)
        if line is None or line in ('QUIT', '__WSL_EOF__'):
            mark('echo_restored.txt')
            return 0
        current = mode()

        if line == '__WSLPING__':
            open_port = current == 'ok' or (
                current == 'drop_once' and was_marked('dropped'))
            print('P 1' if open_port else 'P 0', flush=True)
            continue
        if line == '__WSLINT__':
            # only meaningful while a command is being simulated; ignore idle
            continue
        if line == '__WSLRESTORE__':
            mark('echo_restored.txt')
            continue

        if current in ('down', 'missing'):
            emit_closed()
            return 4
        if current == 'close_alive':
            emit_closed()
            continue
        if current == 'drop_once' and not was_marked('dropped'):
            mark('dropped')
            emit_closed()
            return 4
        if current == 'busy':
            emit_closed('端口被占用。')
            return 4

        parts = line.split('\t')
        if len(parts) < 2:
            continue
        if parts[0] == '__WSLSTREAM__':
            try:
                scmd = base64.b64decode(parts[1]).decode('utf-8')
            except Exception:
                scmd = '?'
            mark('stream_started.txt', scmd)
            # emit a couple of realistic log lines, then wait for Ctrl-C
            lines = [
                '11-06 11:48:38.340   401   410 I system_server: '
                'fake streaming log line\n',
                '11-06 11:48:39.340   401   410 E AndroidRuntime: '
                'fake streaming error\n',
            ]
            for item in lines:
                print('S ' + b64(item), flush=True)
                time.sleep(0.2)
            deadline = time.time() + 10
            interrupted = False
            while time.time() < deadline:
                pending = read_line(0.05)
                if pending == '__WSLINT__':
                    interrupted = True
                    break
                if pending in ('QUIT', '__WSL_EOF__'):
                    mark('echo_restored.txt')
                    return 0
            print('S ' + b64('console:/fake $ '), flush=True)
            print('E STREAM_END', flush=True)
            continue
        marker = parts[0]
        try:
            cmd = base64.b64decode(parts[1]).decode('utf-8')
        except Exception:
            cmd = '?'

        if cmd.strip() == 'pwd':
            output = get_cwd()
        elif cmd.startswith('cd '):
            target = cmd[3:].strip()
            if target:
                set_cwd(posixpath.normpath(posixpath.join(get_cwd(), target))
                        if not target.startswith('/') else target)
            output = ''
        elif cmd.startswith('stty rows '):
            mark('term_size.txt', cmd)
            output = ''
        elif cmd.startswith('stty'):
            if '-echo' in cmd:
                mark('echo_off.txt')
            output = ''
        elif cmd.startswith('sleep'):
            # simulate a long command that is interrupted by __WSLINT__
            interrupted = False
            deadline = time.time() + 10
            while time.time() < deadline:
                pending = read_line(0.05)
                if pending == '__WSLINT__':
                    interrupted = True
                    break
                if pending in ('QUIT', '__WSL_EOF__'):
                    mark('echo_restored.txt')
                    return 0
            output = 'interrupted' if interrupted else 'slept'
        elif cmd.startswith('echo '):
            output = cmd[5:]
        else:
            output = 'fake-result'

        resp = f'{output}\r\n{marker}\r\n{prompt()}'
        print('R ' + b64(resp), flush=True)

    return 0


def main() -> int:
    args = sys.argv[1:]
    script = args[-1] if args else ''
    if 'GetPortNames' in script:
        print('[{"Port": "COM99", "Description": "Fake", "Method": "Fake"}]')
        return 0
    if 'Write-Output "SUCCESS"' in script:
        m = mode()
        if m == 'busy':
            print('PORT_BUSY: fake port busy')
        elif m in ('missing', 'down'):
            print('PORT_NOT_FOUND: fake port missing')
        else:
            print('SUCCESS')
        return 0
    if 'System.IO.StreamReader' in script or \
            '[Console]::In.ReadLine()' in script:
        return resident(script)
    if '__CMD_BEGIN__' in script:
        print('__CMD_BEGIN__')
        print('one-shot output')
        print('__CMD_END__')
        return 0
    return 0


if __name__ == '__main__':
    sys.exit(main())
