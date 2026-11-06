#!/usr/bin/env python3
"""A tiny fake powershell.exe used by the stability tests.

It implements just enough of the scripts wsl_serial.py generates:
  * port detection (GetPortNames)
  * test_connection (SUCCESS / PORT_BUSY / PORT_NOT_FOUND)
  * one-shot command execution
  * the long-lived resident session protocol (E READY, P 0/1, R <b64>,
    E CLOSED, E OPEN_FAIL)

The simulated device state lives in $FAKE_PS_STATE/mode:
  ok          - port open, commands work
  drop_once   - first resident session closes the port once, then recovers
  close_alive - port silently closes while the resident process stays alive
  down        - device unplugged / port does not exist
  busy        - port held by another process
  missing     - port does not exist
"""

import base64
import os
import sys
import time

STATE_DIR = os.environ.get('FAKE_PS_STATE', '/tmp/fake-ps-state')


def mode() -> str:
    try:
        with open(os.path.join(STATE_DIR, 'mode'), 'r') as f:
            return f.read().strip() or 'ok'
    except OSError:
        return 'ok'


def mark_dropped() -> None:
    try:
        with open(os.path.join(STATE_DIR, 'dropped'), 'w') as f:
            f.write(str(time.time()))
    except OSError:
        pass


def was_dropped() -> bool:
    return os.path.exists(os.path.join(STATE_DIR, 'dropped'))


def b64(text: str) -> str:
    return base64.b64encode(text.encode('utf-8')).decode('ascii')


def emit_closed(msg: str = '端口被关闭。') -> None:
    print('E CLOSED ' + b64(msg), flush=True)


def resident() -> int:
    m = mode()
    if m == 'busy':
        print('E OPEN_FAIL Access to the port is denied.', flush=True)
        return 1
    if m in ('down', 'missing'):
        print("E OPEN_FAIL The port 'COM99' does not exist.", flush=True)
        return 1
    print('E READY', flush=True)
    for line in sys.stdin:
        line = line.rstrip('\n')
        if line == 'QUIT' or line == '':
            if line == '':
                continue
            return 0
        parts = line.split('\t')
        marker = parts[0] if parts else ''
        current = mode()

        if marker == '__WSLPING__':
            open_port = current == 'ok' or (
                current == 'drop_once' and was_dropped())
            print('P 1' if open_port else 'P 0', flush=True)
            continue

        if current in ('down', 'missing'):
            emit_closed()
            return 4
        if current == 'close_alive':
            emit_closed()
            continue
        if current == 'drop_once' and not was_dropped():
            mark_dropped()
            emit_closed()
            return 4
        if current == 'busy':
            emit_closed('端口被占用。')
            return 4

        try:
            cmd = base64.b64decode(parts[1]).decode('utf-8')
        except Exception:
            cmd = '?'
        # note: the real cleaner strips lines containing the command,
        # so keep the canned output independent of the command text
        resp = f'fake-result\r\n{marker}\r\n'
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
    if '[Console]::In.ReadLine()' in script:
        return resident()
    if '__CMD_BEGIN__' in script:
        # one-shot fallback: reply with a simple response block
        print('__CMD_BEGIN__')
        print('one-shot output')
        print('__CMD_END__')
        return 0
    return 0


if __name__ == '__main__':
    sys.exit(main())
