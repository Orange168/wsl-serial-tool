#!/usr/bin/env python3.8
# -*- coding: utf-8 -*-
"""
WSL Serial Debug Tool
====================

A fast and reliable serial communication tool for WSL (Windows Subsystem for Linux).
Perfect for debugging Android devices and embedded systems.

Features:
- Fast port detection (< 3 seconds)
- Optimized command execution (1-2s for simple commands)
- Interactive mode with quick response
- Pre-configured for COM58 @ 1500000 baud
- Zero external dependencies

Usage:
    python3 wsl_serial.py -d                 # Find COM ports (--detect)
    python3 wsl_serial.py --connect          # Connect using config
    python3 wsl_serial.py -c "ps -A"         # Execute command
    python3 wsl_serial.py -i                 # Interactive mode (--interactive)
"""

import subprocess
import json
import os
import sys
import re
import time
import base64
import socket
import signal
import threading
try:
    import readline
    READLINE = True
except ImportError:
    READLINE = False
import tempfile
import shutil
import shlex
import configparser
import argparse
import queue as _queue
from typing import List, Dict, Optional


# ---- tunables (env overrides are handy for tests / CI) ----
POWERSHELL = os.environ.get(
    'WSL_SERIAL_POWERSHELL',
    '/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe')
PING_INTERVAL = float(os.environ.get('WSL_SERIAL_PING_INTERVAL', '5'))
RECONNECT_BACKOFF = float(os.environ.get('WSL_SERIAL_RECONNECT_BACKOFF', '2'))
# how long a client request may wait for an in-flight auto-reconnect before
# returning a clear "still disconnected" error
REQUEST_RECONNECT_WAIT = float(
    os.environ.get('WSL_SERIAL_REQUEST_RECONNECT_WAIT', '15'))


def _state_dir() -> str:
    return os.path.expanduser('~/.wsl-serial')


def _server_log_path() -> str:
    return os.path.join(_state_dir(), 'server.log')


def _server_status_path() -> str:
    return os.path.join(_state_dir(), 'server.status.json')


def _configured_port() -> str:
    try:
        cp = configparser.ConfigParser()
        cp.read(os.path.join(_state_dir(), 'config.ini'))
        return cp.get('DEFAULT', 'port', fallback='COMx')
    except Exception:
        return 'COMx'


class WSLSerial:
    """WSL Serial Communication Tool - Final Optimized Version"""

    def __init__(self, config_file=None):
        """Initialize with configuration"""
        if config_file is None:
            # Use global config directory to avoid scattered config files
            config_dir = os.path.expanduser("~/.wsl-serial")
            os.makedirs(config_dir, exist_ok=True)
            self.config_file = os.path.join(config_dir, "config.ini")
        else:
            self.config_file = config_file

        self.config = self._load_config()
        self.temp_dir = tempfile.mkdtemp()
        self.is_connected = False
        self.port = None
        self.baudrate = None
        self._proc = None
        self._q = None
        self._cmd_seq = 0
        self.quiet = False
        self._completion_cache_key = None
        self._completion_cache = []
        # connection state machine: disconnected | connecting | connected |
        # reconnecting. serial_state is what clients/health checks report.
        self.serial_state = 'disconnected'
        self.last_error = None
        self.connected_at = None
        self.reconnect_attempts = 0
        self.reconnect_count = 0
        self.last_reconnect_at = None
        self._ever_connected = False
        self._last_open_error = None
        # interactive UX state
        env_init = os.environ.get('WSL_SERIAL_SHELL_INIT')
        if env_init is not None:
            self.shell_init = env_init.strip() != '0'
        else:
            self.shell_init = self.config.getboolean(
                'DEFAULT', 'shell_init', fallback=True)
        self.prompt_style = self.config.get(
            'DEFAULT', 'prompt_style', fallback='device')
        self.color_mode = self.config.get('DEFAULT', 'color', fallback='auto')
        self.color_enabled = False   # set by main / interactive mode
        self.term_rows = 24
        self.term_cols = 80
        self.device_prompt = None
        self.device_cwd = None
        self._completion_menu_key = None
        self._completion_menu_page = 0
        self._current_prompt = 'serial> '
        self._current_display_prompt = 'serial> '
        self.history_file = os.path.join(_state_dir(), 'history')
        self.saved_commands_file = os.path.join(_state_dir(),
                                                'saved_commands.json')
        self._io_lock = threading.Lock()

        # Setup encoding
        os.environ.update({
            'PYTHONIOENCODING': 'utf-8',
            'LANG': 'en_US.UTF-8',
            'LC_ALL': 'en_US.UTF-8'
        })

    def _load_config(self) -> configparser.ConfigParser:
        """Load configuration file"""
        config = configparser.ConfigParser()
        if os.path.exists(self.config_file):
            config.read(self.config_file)
        else:
            # Create default config with helpful comments
            config['DEFAULT'] = {
                'port': 'COM58',
                'baudrate': '1500000',
                'timeout': '10',
                'shell_init': 'true',
                'prompt_style': 'device',
                'color': 'auto'
            }
            with open(self.config_file, 'w') as f:
                f.write("# WSL Serial Debug Tool Configuration\n")
                f.write("# Global config file: ~/.wsl-serial/config.ini\n")
                f.write("# Edit this file to change default settings\n\n")
                config.write(f)
        return config

    def detect_ports(self) -> List[Dict[str, str]]:
        """Detect available COM ports using optimized method"""
        print("🔍 Detecting COM ports...")

        try:
            # Fast detection using .NET SerialPort
            ps_cmd = '''
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$ports = [System.IO.Ports.SerialPort]::GetPortNames() | Sort-Object
$result = @()
foreach ($port in $ports) {
    $result += @{ Port = $port; Description = "Serial Port"; Method = "DotNet" }
}
if ($result.Count -gt 0) {
    $result | ConvertTo-Json -Depth 2
} else {
    "[]"
}
            '''.strip()

            result = subprocess.run(
                [POWERSHELL, '-Command', ps_cmd],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                universal_newlines=True,
                encoding='utf-8',
                errors='replace',
                timeout=8  # Reduced timeout
            )

            if result.returncode == 0 and result.stdout.strip():
                output = result.stdout.strip()
                if output.startswith('\ufeff'):
                    output = output[1:]

                try:
                    ports_data = json.loads(output)
                    if isinstance(ports_data, dict):
                        ports_data = [ports_data]

                    ports = []
                    for port_info in ports_data:
                        if isinstance(port_info, dict) and 'Port' in port_info:
                            ports.append({
                                'port': port_info['Port'],
                                'description': port_info.get('Description', 'Serial Port'),
                                'method': port_info.get('Method', 'Unknown')
                            })

                    if ports:
                        print(f"✅ Found {len(ports)} COM port(s)")
                        return ports

                except json.JSONDecodeError:
                    pass

        except Exception as e:
            print(f"❌ Detection error: {e}")

        print("❌ No COM ports detected")
        return []

    def test_connection(self, port: str, baudrate: int) -> str:
        """Test if the port can be opened. Returns one of:
        'SUCCESS' | 'PORT_BUSY' | 'PORT_NOT_FOUND' | 'TIMEOUT' | other error text."""
        try:
            ps_script = f'''
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
try {{
    $port = New-Object System.IO.Ports.SerialPort "{port}", {baudrate}
    $port.ReadTimeout = 1500
    $port.WriteTimeout = 1500
    $port.Open()
    if ($port.IsOpen) {{
        $port.Close()
        Write-Output "SUCCESS"
    }} else {{
        Write-Output "FAILED"
    }}
}} catch {{
    $msg = $_.Exception.Message
    if ($msg -match "denied|in use|busy|access") {{ Write-Output "PORT_BUSY: $msg" }}
    elseif ($msg -match "does not exist|not exist|找不到|不存在") {{ Write-Output "PORT_NOT_FOUND: $msg" }}
    else {{ Write-Output "ERROR: $msg" }}
}}
            '''.strip()

            result = subprocess.run(
                [POWERSHELL, '-Command', ps_script],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                universal_newlines=True,
                encoding='utf-8',
                errors='replace',
                timeout=20  # PS cold start can take 10s+ on a loaded Windows host
            )

            out = (result.stdout or '').strip()
            if out.startswith('SUCCESS'):
                return 'SUCCESS'
            if out.startswith('PORT_BUSY'):
                return 'PORT_BUSY'
            if out.startswith('PORT_NOT_FOUND'):
                return 'PORT_NOT_FOUND'
            if out:
                return out
            return 'UNKNOWN_ERROR'

        except subprocess.TimeoutExpired:
            return 'TIMEOUT'
        except Exception as e:
            return f'ERROR: {e}'

    def diagnose_and_pick_port(self, baudrate: int) -> Optional[str]:
        """Interactive helper after a failed connect: scan available ports
        and let the user pick one to save to config."""
        ports = self.detect_ports()
        candidates = [p['port'] for p in ports if p['port'] != 'COM1']
        if not candidates:
            print("❌ 没有可用的 COM 口（除 COM1 外）。请检查设备连接。")
            return None
        print("\n📱 可用端口：")
        for i, p in enumerate(candidates, 1):
            print(f"  {i}. {p}")
        try:
            choice = input(f"选择端口 [1-{len(candidates)}，回车取消]: ").strip()
        except (EOFError, KeyboardInterrupt):
            return None
        if not choice.isdigit() or not (1 <= int(choice) <= len(candidates)):
            print("已取消。")
            return None
        chosen = candidates[int(choice) - 1]
        status = self.test_connection(chosen, baudrate)
        if status != 'SUCCESS':
            print(f"❌ {chosen} 也不可用: {status}")
            return None
        # save to config
        self.config['DEFAULT']['port'] = chosen
        with open(self.config_file, 'w') as f:
            self.config.write(f)
        print(f"✅ 已更新配置 {self.config_file}: port={chosen}")
        return chosen

    @staticmethod
    def _human_error(status: str) -> str:
        """Turn a test_connection()/PowerShell open error into a clear message."""
        low = (status or '').lower()
        if status == 'PORT_BUSY':
            return '端口被占用或没有访问权限（另一个程序/残留进程正持有该串口）'
        if status == 'PORT_NOT_FOUND':
            return '端口不存在（设备未接入、已拔出或端口号配置错误）'
        if status == 'TIMEOUT':
            return 'PowerShell 响应超时（Windows 侧繁忙或 WSL 互操作异常）'
        if 'denied' in low or 'in use' in low or 'busy' in low or \
                '拒绝访问' in status or '占用' in status:
            return f'端口被占用或没有访问权限: {status}'
        if 'does not exist' in low or 'not exist' in low or \
                '不存在' in status or '找不到' in status:
            return f'端口不存在（设备未接入或已拔出）: {status}'
        return status or '未知错误'

    def connect(self, port: str = None, baudrate: int = None) -> bool:
        """Connect to device. On failure, explains WHY (port busy vs port
        config wrong) and offers interactive port re-selection."""
        port = port or self.config.get('DEFAULT', 'port')
        baudrate = baudrate or self.config.getint('DEFAULT', 'baudrate')
        self.port = port
        self.baudrate = baudrate
        self.serial_state = 'connecting'

        if not self.quiet: print(f"🔌 Connecting to {port} @ {baudrate}...")

        status = self.test_connection(port, baudrate)
        if status == 'SUCCESS':
            self.is_connected = True
            session_ok = self.start_session()
            self.serial_state = 'connected'
            self.connected_at = time.time()
            self.reconnect_attempts = 0
            if session_ok:
                self.last_error = None
                if not self.quiet: print("✅ Connected successfully")
            else:
                # one-shot fallback still works, but make the degraded state
                # visible instead of silently pretending everything is fine
                self.last_error = self._last_open_error
                if not self.quiet:
                    print(f"⚠️ 常驻会话未启动: {self._last_open_error}")
                    print("   已回退到逐条命令模式（连接仍可用，但响应会变慢）")
                    print("✅ Connected successfully (one-shot mode)")
            return True

        # explain the failure mode
        self.is_connected = False
        self.serial_state = 'disconnected'
        self.last_error = self._human_error(status)
        if status == 'PORT_BUSY':
            print(f"❌ {port} 被占用 —— 可能有残留进程持有串口（wsl-serial/python/putty）。")
            print("   排查: wsl-serial --force-release-port "
                  f"{port}  或关闭占用串口的程序")
        elif status == 'PORT_NOT_FOUND':
            print(f"❌ {port} 不存在 —— 配置的端口不对或设备未接入。")
        elif status == 'TIMEOUT':
            print(f"❌ PowerShell 超时 —— Windows 侧响应异常，可重试。")
        else:
            print(f"❌ 连接失败: {status}")

        # interactive rescue: pick another port
        if sys.stdin.isatty():
            try:
                answer = input("🔍 搜索可用端口并重新选择? [Y/n]: ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                answer = 'n'
            if answer in ('', 'y', 'yes'):
                chosen = self.diagnose_and_pick_port(baudrate)
                if chosen:
                    return self.connect(chosen, baudrate)
        else:
            if not self.quiet:
                print("💡 非交互环境，跳过端口选择。可运行 'wsl-serial -d' 查看可用端口。")
        return False

    def _build_ps_command_block(self, command: str, marker: str, read_timeout: int,
                               initial_wait: int, max_attempts: int,
                               check_interval: int) -> str:
        """Build a PowerShell block that sends one command (base64-encoded to
        survive quotes/$(...)/$ chars) and reads until a unique echo marker."""
        cmd_b64 = base64.b64encode(command.encode('utf-8')).decode('ascii')
        return f'''
    $cmd = [System.Text.Encoding]::UTF8.GetString([Convert]::FromBase64String("{cmd_b64}"))
    $port.WriteLine($cmd)
    $port.WriteLine("echo {marker}")
    Start-Sleep -Milliseconds {initial_wait}

    $response = ""
    $attempts = 0
    $hasData = $false
    $emptyReads = 0

    while ($attempts -lt {max_attempts}) {{
        if ($port.BytesToRead -gt 0) {{
            $data = $port.ReadExisting()
            $response += $data
            $hasData = $true
            $emptyReads = 0
            if ($response -match "{marker}") {{ break }}
        }} else {{
            if ($hasData) {{
                $emptyReads++
                if ($emptyReads -ge 3) {{ break }}
            }}
        }}
        Start-Sleep -Milliseconds {check_interval}
        $attempts++
    }}
    Write-Output "__CMD_BEGIN__"
    [Console]::WriteLine($response)
    Write-Output "__CMD_END__"
'''

    def _ps_runner(self, ps_script: str, timeout: int):
        """Run a PowerShell script once."""
        return subprocess.run(
            [POWERSHELL, '-Command', ps_script],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
            encoding='utf-8',
            errors='replace',
            timeout=timeout
        )

    # ---- Resident session (long-lived PowerShell holding the port open) ----

    RESIDENT_PS = r"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
function Emit-Lost([string]$msg) {
    $b64 = [Convert]::ToBase64String([System.Text.Encoding]::UTF8.GetBytes($msg))
    [Console]::Out.WriteLine("E CLOSED " + $b64)
    [Console]::Out.Flush()
}
$port = New-Object System.IO.Ports.SerialPort "%PORT%", %BAUD%
$port.ReadTimeout = 2000
$port.WriteTimeout = 1500
$port.Encoding = [System.Text.Encoding]::UTF8
try {
    $port.Open()
} catch {
    [Console]::Out.WriteLine("E OPEN_FAIL " + $_.Exception.Message)
    [Console]::Out.Flush()
    exit 1
}
try {
    if (-not $port.IsOpen) { throw "serial port closed right after open" }
} catch {
    Emit-Lost $_.Exception.Message
    try { $port.Close() } catch {}
    exit 2
}
# wake the shell: send newlines until a real prompt comes back (the device
# shell can stall for a few seconds after the port is reopened)
$woke = $false
try {
    for ($i = 0; $i -lt 20; $i++) {
        if (-not $port.IsOpen) { throw "serial port closed while waking device" }
        $port.WriteLine("")
        Start-Sleep -Milliseconds 300
        if ($port.BytesToRead -gt 0) {
            $peek = $port.ReadExisting()
            if ($peek -match "[#$]") { $woke = $true; break }
        }
    }
    $port.DiscardInBuffer()
} catch {
    Emit-Lost $_.Exception.Message
    try { $port.Close() } catch {}
    exit 3
}
# one-time device shell init: restore echo (after a crash), match the local
# terminal width, and disable device-side echo so commands are not redrawn.
$initApplied = $false
if (%INIT% -eq 1 -and $woke) {
    try {
        $port.WriteLine("stty echo")
        Start-Sleep -Milliseconds 250
        $port.WriteLine("stty rows %ROWS% cols %COLS%")
        Start-Sleep -Milliseconds 200
        $port.WriteLine("export TERM=xterm-256color")
        Start-Sleep -Milliseconds 100
        $port.WriteLine("alias ll='ls -l'; alias la='ls -a'; alias l='ls -CF'")
        Start-Sleep -Milliseconds 150
        $port.WriteLine("stty -echo")
        Start-Sleep -Milliseconds 200
        # wait until the no-echo command has actually been executed; without
        # this the first user command can race the init and still be echoed
        $port.WriteLine("echo __WSLINIT_DONE__")
        $initBuf = ""
        $initDeadline = (Get-Date).AddMilliseconds(2000)
        while ((Get-Date) -lt $initDeadline) {
            if ($port.BytesToRead -gt 0) { $initBuf += $port.ReadExisting() }
            if ($initBuf -match "__WSLINIT_DONE__") { break }
            Start-Sleep -Milliseconds 50
        }
        $port.DiscardInBuffer()
        $initApplied = $true
    } catch {}
}
[Console]::Out.WriteLine($(if ($woke) { "E READY" } else { "E NOWAKE" }))
[Console]::Out.Flush()

function Restore-Echo {
    if ($initApplied) {
        try {
            $port.WriteLine("stty echo")
            Start-Sleep -Milliseconds 300
        } catch {}
    }
}

# Asynchronous stdin: the command loop can poll for Ctrl-C (and ping/quit)
# while it is waiting for the device response.
$script:reader = $null
$script:readTask = $null
try {
    $stdin = [Console]::OpenStandardInput()
    $script:reader = New-Object System.IO.StreamReader($stdin, [System.Text.Encoding]::UTF8)
    $script:readTask = $script:reader.ReadLineAsync()
} catch {
    $script:reader = $null
    $script:readTask = $null
}

function Next-Line {
    if ($null -eq $script:readTask) {
        $line = [Console]::In.ReadLine()
        if ($null -eq $line) { return "__WSL_EOF__" }
        return $line
    }
    while ($true) {
        try {
            if ($script:readTask.Wait(500)) {
                $line = $script:readTask.Result
                if ($null -eq $line) { return "__WSL_EOF__" }
                $script:readTask = $script:reader.ReadLineAsync()
                return $line
            }
        } catch {
            return "__WSL_EOF__"
        }
    }
}

function Poll-Line {
    if ($null -eq $script:readTask) { return $null }
    if (-not $script:readTask.IsCompleted) { return $null }
    try {
        $line = $script:readTask.Result
        if ($null -eq $line) { return "__WSL_EOF__" }
        $script:readTask = $script:reader.ReadLineAsync()
        return $line
    } catch {
        return "__WSL_EOF__"
    }
}

function Handle-Control([string]$line) {
    if ($line -eq "__WSLPING__") {
        $open = "0"
        try {
            if ($null -ne $port -and $port.IsOpen) { $open = "1" }
        } catch {}
        [Console]::Out.WriteLine("P " + $open)
        [Console]::Out.Flush()
        return "__HANDLED__"
    }
    if ($line -eq "__WSLINT__") {
        # real SIGINT for the foreground device process
        try { $port.Write([char]3) } catch {}
        return "__HANDLED__"
    }
    if ($line -eq "__WSLRESTORE__") {
        Restore-Echo
        return "__HANDLED__"
    }
    if ($line -eq "QUIT" -or $line -eq "__WSL_EOF__") {
        Restore-Echo
        return "__EXIT__"
    }
    return ""
}

while ($true) {
    $line = Next-Line
    $ctl = Handle-Control $line
    if ($ctl -eq "__EXIT__") { break }
    if ($ctl -eq "__HANDLED__") { continue }
    if ($null -eq $line -or $line -eq "") { continue }
    $parts = $line.Split("`t")
    if ($parts.Count -lt 2) { continue }
    if ($parts[0] -eq "__WSLSTREAM__") {
        try {
            $scmd = [System.Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($parts[1]))
        } catch {
            [Console]::Out.WriteLine("E STREAM_END")
            [Console]::Out.Flush()
            continue
        }
        # cancel any command left running by a previous timeout, then start
        try { $port.Write([char]3) } catch {}
        Start-Sleep -Milliseconds 150
        try { $port.DiscardInBuffer() } catch {}
        $port.WriteLine($scmd)
        $interrupted = $false
        $quiet = 0
        $tail = ""
        while ($true) {
            while ($true) {
                $pending = Poll-Line
                if ($null -eq $pending -or $pending -eq "") { break }
                if ($pending -eq "__WSLINT__") {
                    try { $port.Write([char]3) } catch {}
                    $interrupted = $true
                } elseif ($pending -eq "__WSLRESTORE__") {
                    Restore-Echo
                } elseif ($pending -eq "QUIT" -or $pending -eq "__WSL_EOF__") {
                    try { $port.Write([char]3) } catch {}
                    Restore-Echo
                    try { $port.Close() } catch {}
                    exit 0
                } elseif ($pending -eq "__WSLPING__") {
                    [void](Handle-Control $pending)
                }
            }
            if ($port.BytesToRead -gt 0) {
                $chunk = $port.ReadExisting()
                if ($chunk.Length -gt 0) {
                    $tail = $tail + $chunk
                    if ($tail.Length -gt 600) { $tail = $tail.Substring($tail.Length - 600) }
                    $sb64 = [Convert]::ToBase64String([System.Text.Encoding]::UTF8.GetBytes($chunk))
                    [Console]::Out.WriteLine("S " + $sb64)
                    [Console]::Out.Flush()
                    $quiet = 0
                }
            } else {
                $quiet++
            }
            if ($interrupted -and $quiet -ge 8) { break }
            if (-not $interrupted -and $quiet -ge 12 -and
                $tail -match "(?m)(?:^|\r?\n)(?:\d+\|)?[A-Za-z0-9_.@-]+:/[^\r\n]*[#$]\s*$") {
                break
            }
            Start-Sleep -Milliseconds 80
        }
        [Console]::Out.WriteLine("E STREAM_END")
        [Console]::Out.Flush()
        continue
    }
    $marker = $parts[0]
    try {
        $cmd = [System.Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($parts[1]))
    } catch {
        [Console]::Out.WriteLine("E BAD_B64")
        [Console]::Out.Flush()
        continue
    }
    $response = ""
    $attempts = 0
    $emptyReads = 0
    $hasData = $false
    try {
        if (-not $port.IsOpen) { throw "serial port closed" }
        $port.DiscardInBuffer()
        $port.WriteLine($cmd)
        $port.WriteLine("echo " + $marker)
        while ($attempts -lt 45) {
            # process control lines (Ctrl-C / ping / quit) while busy
            while ($true) {
                $pending = Poll-Line
                if ($null -eq $pending -or $pending -eq "") { break }
                $pctl = Handle-Control $pending
                if ($pctl -eq "__EXIT__") {
                    try { $port.Close() } catch {}
                    exit 0
                }
            }
            if ($port.BytesToRead -gt 0) {
                $response += $port.ReadExisting()
                $hasData = $true
                $emptyReads = 0
                # break only when the marker appears at the START of a line
                if ([regex]::IsMatch($response, "(?m)^" + [regex]::Escape($marker))) { break }
            } else {
                if ($hasData) {
                    $emptyReads++
                    if ($emptyReads -ge 4) { break }
                }
            }
            Start-Sleep -Milliseconds 80
            $attempts++
        }
    } catch {
        # The port was closed/unplugged. Report a distinguishable event and
        # exit so the server supervisor reopens a fresh SerialPort.
        Emit-Lost $_.Exception.Message
        try { $port.Close() } catch {}
        exit 4
    }
    $b64 = [Convert]::ToBase64String([System.Text.Encoding]::UTF8.GetBytes($response))
    [Console]::Out.WriteLine("R " + $b64)
    [Console]::Out.Flush()
}
try { $port.Close() } catch {}
"""

    @staticmethod
    def _pump_output(proc, q):
        """Move PowerShell stdout lines into a queue (thread target)."""
        try:
            for line in proc.stdout:
                q.put(line)
        except Exception:
            pass
        finally:
            q.put(None)  # EOF marker: the PowerShell process exited

    @staticmethod
    def _decode_b64_text(data: str) -> str:
        try:
            return base64.b64decode(data.strip()).decode('utf-8',
                                                          errors='replace')
        except Exception:
            return (data or '').strip()

    def start_session(self) -> bool:
        """Start (or restart) the resident PowerShell session holding the
        serial port open. On failure records a human-readable reason in
        self._last_open_error and returns False."""
        self.stop_session()
        self._last_open_error = None
        script = (self.RESIDENT_PS
                  .replace('%PORT%', str(self.port))
                  .replace('%BAUD%', str(self.baudrate))
                  .replace('%ROWS%', str(self.term_rows))
                  .replace('%COLS%', str(self.term_cols))
                  .replace('%INIT%', '1' if self.shell_init else '0'))
        try:
            proc = subprocess.Popen(
                [POWERSHELL, '-NoProfile', '-NonInteractive', '-Command', script],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                universal_newlines=True, encoding='utf-8', errors='replace',
                bufsize=1)
        except Exception as e:
            self._last_open_error = f'无法启动 PowerShell: {e}'
            if not self.quiet:
                print(f"⚠️ 常驻会话启动失败: {e} (回退到逐条命令模式)")
            return False

        # wait for the READY banner (PS cold start can exceed 8s on a loaded
        # Windows host)
        q = _queue.Queue()
        threading.Thread(target=self._pump_output, args=(proc, q),
                         daemon=True).start()

        def kill_proc():
            try:
                proc.kill()
            except Exception:
                pass
            try:
                proc.wait(timeout=2)
            except Exception:
                pass

        banner = None
        deadline = time.time() + 30
        while time.time() < deadline:
            try:
                raw = q.get(timeout=max(0.1, deadline - time.time()))
            except Exception:
                break
            if raw is None:
                self._last_open_error = '常驻串口会话意外退出'
                kill_proc()
                return False
            line = raw.strip()
            if not line:
                continue
            if line.startswith('E OPEN_FAIL'):
                msg = line[len('E OPEN_FAIL'):].strip()
                self._last_open_error = self._human_error(msg)
                kill_proc()
                if not self.quiet:
                    print(f"⚠️ 串口打开失败: {self._last_open_error}")
                return False
            if line.startswith('E CLOSED'):
                msg = self._decode_b64_text(line[len('E CLOSED'):])
                self._last_open_error = f'端口在启动过程中被关闭: {msg}'
                kill_proc()
                if not self.quiet:
                    print(f"⚠️ {self._last_open_error}")
                return False
            if line.startswith('E READY') or line.startswith('E NOWAKE'):
                banner = line
                break
            if line.startswith('E '):
                self._last_open_error = line[2:].strip()
                kill_proc()
                return False
            # ignore unrelated PowerShell noise and keep waiting

        if banner is None:
            kill_proc()
            self._last_open_error = '常驻串口会话启动超时（PowerShell 无响应）'
            if not self.quiet:
                print("⚠️ 常驻会话无响应 (回退到逐条命令模式)")
            return False

        # E READY (shell awake) or E NOWAKE (shell didn't answer wake pings;
        # session still usable, empty-retry will cover the first commands)
        self._proc = proc
        self._q = q
        self._cmd_seq = 0
        self.serial_state = 'connected'
        self.connected_at = time.time()
        self.last_error = None
        if self._ever_connected:
            # every successful reopen after the first counts as a reconnect
            self.reconnect_count += 1
            self.last_reconnect_at = time.time()
        else:
            self._ever_connected = True
        if not self.quiet:
            print("⚡ Resident session active (port held open)")
            if banner.startswith('E NOWAKE'):
                print("⚠️ 设备 shell 暂未应答（板子可能正在启动），首条命令可能为空")

        # seed the prompt/cwd (also verifies the session is usable after the
        # async stdin switch); failure must not fail the connection
        self.device_prompt = None
        for _ in range(2):
            try:
                probe = self._session_execute('pwd', timeout=5)
                if probe is not None and probe.get('ok'):
                    self._finish_response(probe['output'], 'pwd',
                                          probe['marker'])
                    break
            except Exception:
                pass
            time.sleep(0.25)
        return True

    def _session_alive(self) -> bool:
        return getattr(self, '_proc', None) is not None and \
            self._proc.poll() is None

    def _mark_serial_lost(self, detail: str = None):
        self.serial_state = 'reconnecting'
        self.last_error = detail or '串口连接已断开（端口被关闭）'
        if not self.quiet:
            print(f"⚠️ 串口连接断开: {self.last_error}")

    def _read_protocol_line(self, deadline: float):
        """Read one resident-session protocol line. Returns
        ('R', b64) | ('P', '0'/'1') | ('CLOSED', msg) | ('E', msg) or
        raises queue.Empty on timeout."""
        while True:
            remaining = deadline - time.time()
            if remaining <= 0:
                raise _queue.Empty
            try:
                raw = self._q.get(timeout=remaining)
            except KeyboardInterrupt:
                # local (non-server) mode: turn Ctrl-C into a device SIGINT
                if self.send_interrupt():
                    if not self.quiet:
                        print("\n⏹ 已发送 Ctrl-C，等待设备返回...", flush=True)
                    continue
                raise
            if raw is None:
                raise EOFError('resident session exited')
            if not raw:
                continue
            line = raw.rstrip('\r\n')
            if line.startswith('R '):
                return ('R', line[2:])
            if line.startswith('P '):
                return ('P', line[2:].strip())
            if line.startswith('S '):
                return ('S', line[2:].strip())
            if line.startswith('E CLOSED'):
                return ('CLOSED', self._decode_b64_text(line[len('E CLOSED'):]))
            if line.startswith('E '):
                return ('E', line[2:].strip())
            # ignore anything else (stale/unknown)
            # a stale R line from a timed-out command must not be returned
            # as the answer to the next command; keep reading

    def _session_roundtrip(self, marker: str, payload: str,
                           timeout: float):
        """One request/response over the resident session. Returns a dict
        {ok, output, marker, error, detail} or None if the session is
        dead/unresponsive."""
        if not self._session_alive() or self._q is None or self._proc is None:
            return None
        try:
            with self._io_lock:
                self._proc.stdin.write(f"{marker}\t{payload}\n")
                self._proc.stdin.flush()
        except Exception as e:
            self.last_error = f'串口会话写入失败: {e}'
            return None
        deadline = time.time() + timeout
        try:
            while True:
                kind, value = self._read_protocol_line(deadline)
                if kind == 'R':
                    try:
                        resp = base64.b64decode(value).decode('utf-8',
                                                              errors='replace')
                    except Exception as e:
                        return {'ok': False, 'output': '', 'marker': marker,
                                'error': 'bad_response',
                                'detail': f'无法解码会话响应: {e}'}
                    return {'ok': True, 'output': resp, 'marker': marker,
                            'error': None, 'detail': None}
                if kind == 'CLOSED':
                    self._mark_serial_lost(value or '串口端口被关闭')
                    return {'ok': False, 'output': '', 'marker': marker,
                            'error': 'serial_closed',
                            'detail': value or self.last_error}
                if kind == 'E':
                    return {'ok': False, 'output': '', 'marker': marker,
                            'error': 'session_error', 'detail': value}
                # 'P' replies are only expected for probes; ignore here
        except _queue.Empty:
            self.last_error = '串口会话响应超时'
            # do not leave a possibly long-running device command alive
            self.send_interrupt()
            return None
        except EOFError:
            self.last_error = '常驻串口会话已退出'
            return None
        except Exception as e:
            self.last_error = f'串口会话异常: {e}'
            return None

    def _session_execute(self, command: str, timeout: float = 10.0):
        """Send one command over the resident session.
        Returns {'ok', 'output', 'marker', 'error', 'detail'}.
        None means the session is dead/unresponsive (caller should reconnect)."""
        if not self._session_alive() or self._q is None or self._proc is None:
            return None
        self._cmd_seq += 1
        marker = f"__WSLRES_{self._cmd_seq}__"
        payload = base64.b64encode(command.encode('utf-8')).decode('ascii')
        started = time.time()
        res = self._session_roundtrip(marker, payload, timeout)
        if res is None:
            return None
        if res['ok'] and res['output'].strip() == '':
            # A completely empty response is usually a lost wake-up (the
            # device shell was asleep). Drain stale lines, then retry once.
            stale = 0
            try:
                while True:
                    self._q.get_nowait()
                    stale += 1
            except Exception:
                pass
            if stale and not self.quiet:
                print(f"⚠️ 丢弃 {stale} 条过期会话响应")
            time.sleep(0.3)
            remaining = timeout - (time.time() - started)
            if remaining > 1:
                self._cmd_seq += 1
                marker = f"__WSLRES_{self._cmd_seq}__"
                res2 = self._session_roundtrip(marker, payload, remaining)
                if res2 is not None:
                    res = res2
        return res

    def stop_session(self):
        """Shut down the resident session cleanly."""
        proc = getattr(self, '_proc', None)
        if proc is None:
            return
        try:
            if proc.poll() is None:
                # ask the session to restore device echo before leaving
                try:
                    with self._io_lock:
                        proc.stdin.write("__WSLRESTORE__\n")
                        proc.stdin.flush()
                    time.sleep(0.35)
                except Exception:
                    pass
                with self._io_lock:
                    proc.stdin.write("QUIT\n")
                    proc.stdin.flush()
                try:
                    proc.wait(timeout=3)
                except Exception:
                    proc.kill()
                    try:
                        proc.wait(timeout=2)
                    except Exception:
                        pass
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        self._proc = None
        self._q = None
        self._cmd_seq = 0

    def session_ping(self, timeout: float = 3.0) -> bool:
        """Check that the resident session is alive AND its serial handle is
        still open. Never writes to the device."""
        if not self._session_alive() or self._q is None or self._proc is None:
            return False
        try:
            with self._io_lock:
                self._proc.stdin.write("__WSLPING__\n")
                self._proc.stdin.flush()
        except Exception as e:
            self.last_error = f'串口会话写入失败: {e}'
            return False
        deadline = time.time() + timeout
        try:
            while True:
                kind, value = self._read_protocol_line(deadline)
                if kind == 'P':
                    if value == '1':
                        return True
                    self._mark_serial_lost('串口句柄已关闭（PING 返回 0）')
                    return False
                if kind == 'CLOSED':
                    self._mark_serial_lost(value)
                    return False
                if kind == 'E':
                    self.last_error = value
                    return False
                # skip stale R lines
        except _queue.Empty:
            self.last_error = '串口会话无响应（PING 超时）'
            return False
        except EOFError:
            self.last_error = '常驻串口会话已退出'
            return False
        except Exception as e:
            self.last_error = f'串口会话异常: {e}'
            return False

    def send_interrupt(self) -> bool:
        """Ask the resident session to write Ctrl-C to the serial port."""
        if not self._session_alive() or self._proc is None:
            return False
        try:
            with self._io_lock:
                self._proc.stdin.write("__WSLINT__\n")
                self._proc.stdin.flush()
            return True
        except Exception as e:
            self.last_error = f'发送中断失败: {e}'
            return False

    def stream_command(self, command: str, on_chunk, stop_event=None) -> bool:
        """Run a real-time device command and forward serial chunks.

        The resident session emits ``S <b64>`` chunks and finally
        ``E STREAM_END``. Ctrl-C handling is done by the server interrupt
        handler (or by _read_protocol_line in local mode)."""
        if (not self.is_connected or self.serial_state != 'connected' or
                not self._session_alive() or self._proc is None):
            return False
        payload = base64.b64encode(command.encode('utf-8')).decode('ascii')
        try:
            with self._io_lock:
                self._proc.stdin.write(f"__WSLSTREAM__\t{payload}\n")
                self._proc.stdin.flush()
        except Exception as e:
            self.last_error = f'实时命令发送失败: {e}'
            return False

        tail = ''
        drain_deadline = None
        while True:
            try:
                kind, value = self._read_protocol_line(time.time() + 1.0)
            except _queue.Empty:
                if stop_event is not None and stop_event.is_set():
                    if drain_deadline is None:
                        self.send_interrupt()
                        drain_deadline = time.time() + 4
                        continue
                    if time.time() > drain_deadline:
                        return False
                continue
            except EOFError:
                self.last_error = '常驻串口会话已退出'
                return False
            except Exception as e:
                self.last_error = f'实时命令异常: {e}'
                return False

            if kind == 'S':
                try:
                    data = base64.b64decode(value).decode('utf-8',
                                                          errors='replace')
                except Exception:
                    continue
                tail = (tail + data)[-600:]
                try:
                    on_chunk(data)
                except Exception:
                    if stop_event is not None:
                        stop_event.set()
                    self.send_interrupt()
                    if drain_deadline is None:
                        drain_deadline = time.time() + 4
                    continue
                if stop_event is not None and stop_event.is_set():
                    if drain_deadline is None:
                        self.send_interrupt()
                        drain_deadline = time.time() + 4
                continue
            if kind == 'CLOSED':
                self._mark_serial_lost(value)
                return False
            if kind == 'E':
                if value.startswith('STREAM_END'):
                    # last prompt is at the end of the streamed tail
                    for line in reversed(tail.replace('\r\n', '\n')
                                         .replace('\r', '\n').split('\n')):
                        if self._looks_like_device_prompt(line):
                            prompt, cwd = self._extract_prompt(line)
                            if prompt:
                                self.device_prompt = prompt
                            if cwd:
                                self.device_cwd = cwd
                            break
                    return True
                self.last_error = value
                return False
            # ignore P/unknown lines

    def reconnect_once(self) -> bool:
        """Stop the old resident session and open a fresh one (one attempt)."""
        self.stop_session()
        self.serial_state = 'connecting'
        self.reconnect_attempts += 1
        if self.start_session():
            self.is_connected = True
            self.serial_state = 'connected'
            self.reconnect_attempts = 0
            self.last_error = None
            return True
        self.is_connected = False
        self.serial_state = 'reconnecting'
        self.last_error = self._last_open_error or '串口重连失败'
        return False

    def reconnect(self, timeout: float = 30.0, announce: bool = True) -> bool:
        """Keep trying to reopen the serial port until timeout."""
        started = time.time()
        while time.time() - started < timeout:
            attempt = self.reconnect_attempts + 1
            if announce and not self.quiet:
                print(f"🔄 重连串口 {self.port} (第 {attempt} 次)...")
            if self.reconnect_once():
                if announce and not self.quiet:
                    print(f"✅ 串口已重新连接 ({self.port} @ {self.baudrate})")
                return True
            if announce and not self.quiet:
                print(f"   ❌ {self.last_error}")
            remaining = timeout - (time.time() - started)
            if remaining <= 0:
                break
            time.sleep(min(2.0, remaining))
        if announce and not self.quiet:
            print(f"❌ 重连失败: {self.last_error}")
        return False

    def execute_command(self, command: str) -> str:
        """Execute a single command; prefers the resident session, falls back
        to a one-shot PowerShell run."""
        if not self.is_connected:
            return "Error: Not connected"

        if self.serial_state != 'connected' or not self._session_alive():
            if not self.quiet:
                print("⚠️ 串口未连接，正在尝试重连...")
            self.reconnect(timeout=10, announce=not self.quiet)

        for _attempt in range(2):
            if not self._session_alive():
                self.start_session()
            if not self._session_alive():
                break
            r = self._session_execute(command)
            if r is None:
                if not self.quiet:
                    print("⚠️ 串口会话无响应，正在重启会话...")
                self.stop_session()
                continue
            if r['ok']:
                return self._finish_response(r['output'], command, r['marker'])
            if r['error'] == 'serial_closed':
                detail = r.get('detail') or self.last_error
                if not self.quiet:
                    print(f"⚠️ 串口连接断开: {detail}")
                self.stop_session()
                if self.reconnect(timeout=10, announce=not self.quiet):
                    r2 = self._session_execute(command)
                    if r2 is not None and r2['ok']:
                        return self._finish_response(r2['output'], command,
                                                     r2['marker'])
                return (f"Error: 串口连接已断开（{detail}）。自动重连未成功，"
                        "请检查设备/端口后输入 reconnect")
            return f"Error: {r.get('detail') or r['error']}"

        # no usable resident session: release the port for the one-shot path
        self.stop_session()

        # ---- one-shot fallback ----
        read_timeout = 2000
        marker = "__WSLEOF__"
        body = self._build_ps_command_block(command, marker, read_timeout,
                                            150, 15, 80)
        ps_script = f'''
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
try {{
    $port = New-Object System.IO.Ports.SerialPort "{self.port}", {self.baudrate}
    $port.ReadTimeout = {read_timeout}
    $port.WriteTimeout = 1500
    $port.Encoding = [System.Text.Encoding]::UTF8
    $port.Open()
    if ($port.IsOpen) {{
{body}        $port.Close()
    }}
}} catch {{
    Write-Output "ERROR: $($_.Exception.Message)"
}}
'''.strip()

        try:
            result = self._ps_runner(ps_script, 8)
            if result.returncode == 0:
                out = result.stdout
                if 'ERROR:' in out:
                    return f"Error: {out.strip()}"
                m = re.search(r'__CMD_BEGIN__\r?\n(.*?)\r?\n?__CMD_END__', out, re.S)
                if m:
                    return self._clean_response(m.group(1), command, marker)
                return out.strip()
            else:
                return f"Error: {result.stderr.strip() or 'PowerShell failed'}"
        except subprocess.TimeoutExpired:
            return "Error: Command timeout"
        except Exception as e:
            return f"Error: {e}"

    @staticmethod
    def _clean_response(response: str, command: str,
                        marker: str = None) -> str:
        """Clean raw serial response.

        Raw stream typically looks like (with terminal echo ON):
            <cmd-fragment1>\\r\\r\\n<prompt> <command>\\r\\r\\n<output>\\r\\n
            <prompt> echo <marker>\\r\\r\\n<marker>\\r\\n<prompt>
        The device's serial echo can split the first line, so we remove any
        line containing the command, the marker, or a shell prompt.
        """
        # Long commands can still trigger the tty line-editor redraw even
        # when echo is disabled (the shell redraws wrapped input using
        # "<" + backspaces). Drop that visible echo before cleaning lines.
        if response and command:
            probe = response[:4000]
            if re.search(r'<\x08{3,}', probe):
                key = command.strip()[:8]
                if key and key in probe.replace('\x08', ''):
                    idx = probe.rfind('\x08')
                    end = response.find('\r\r\n', idx)
                    if end != -1:
                        response = response[end + 3:]
        lines = response.replace('\r', '').split('\n')
        esc = re.escape(command)
        # lenient marker match: serial fragmentation can split the marker or
        # the echo of our own 'echo <marker>' command into partial lines
        cleaned = []
        for ln in lines:
            stripped = ln.strip()
            if marker and (marker in ln or '__WSLRES' in ln
                           or stripped.startswith('__WSLR')):
                continue
            # truncated marker fragments (serial fragmentation cuts
            # '__WSLRES_<seq>__' anywhere; e.g. 'ES_51__', '__WSLR', 'RES_5')
            if re.fullmatch(r'[WSLRES\d_]+', stripped) and \
               re.search(r'(WSLRES|WSLR|RES_|ES_|S_\d|\d__|_$)', stripped):
                continue
            # shell interrupt/echo artifacts from a Ctrl-C
            if stripped in ('^C', '^C^C', '^\\', '^\\^\\'):
                continue
            # truncated prompt fragments
            if stripped in ('conso', 'cons', 'con', 'console', 'console:', 'console:/'):
                continue
            # truncated prompt fragment like 'conso' / 'console:/' alone
            if stripped and 'console:/'.startswith(stripped) and len(stripped) < 10:
                continue
            # exact or fragmentary echo of the command we sent
            if command in ln or re.fullmatch(r'\s*' + esc + r'\s*', ln):
                continue
            # 'echo <marker>' command echo and its output were both marker lines
            if re.match(r'^\s*echo\s+' + (re.escape(marker) if marker else r'\S+') + r'\s*$',
                        ln):
                continue
            # shell prompt lines: "console:/ $ ...", "root@xxx:~# ...",
            # "console:/ #" etc.
            if re.match(r'^(\S+[:/~].*)?[#$]\s', ln) and command not in ln:
                # keep lines that are actual output containing '#' inside
                # content; only strip when line ENDS with prompt-ish pattern
                # i.e. starts with a prompt prefix
                if re.match(r'^\S+[:/~\s]*[#$]', ln) or ln.strip() in ('#', '$'):
                    continue
            cleaned.append(ln)
        text = '\n'.join(cleaned)
        # trailing prompt without newline
        text = re.sub(r'\n?\S+[:/~][^\n]*[#$]\s*$', '', text)
        return text.strip()

    def _extract_prompt(self, raw: str, marker: str = None):
        """Extract the device prompt/cwd from the tail of a raw response.
        Returns (prompt, cwd) or (None, None)."""
        if not raw:
            return None, None
        segment = raw
        if marker:
            idx = raw.rfind(marker)
            if idx >= 0:
                segment = raw[idx + len(marker):]
        # ANSI sequences can wrap the prompt on some shells
        plain = re.sub(r'\x1b\[[0-9;?]*[ -/]*[@-~]', '', segment)
        plain = plain.replace('\r\n', '\n').replace('\r', '\n')
        for line in plain.split('\n'):
            s = line.strip()
            if not s or len(s) > 160:
                continue
            m = re.match(r'^(?P<prefix>(?:\d+\|)?)(?P<body>.*?)'
                         r'(?P<sym>[#$])$', s)
            if not m:
                continue
            body = m.group('body').strip()
            if not body:
                return s, None          # bare '#' / '$' prompt
            # prompts look like console:/path, root@host:/path or /path;
            # require ':' or '@' or a leading '/' to avoid output lines
            if ':' not in body and '@' not in body and \
                    not body.startswith('/'):
                continue
            cwd = None
            cm = re.search(r':(?P<cwd>/[^\s:#$]*)', s)
            if cm:
                cwd = cm.group('cwd')
            elif body.startswith('/'):
                cwd = body.split()[0]
            return s, cwd
        return None, None

    def _finish_response(self, raw: str, command: str,
                         marker: str = None) -> str:
        """Update prompt/cwd metadata, then return the cleaned output."""
        prompt, cwd = self._extract_prompt(raw, marker)
        if prompt:
            self.device_prompt = prompt
        if cwd:
            self.device_cwd = cwd
        return self._clean_response(raw, command, marker)

    def execute_batch(self, commands: List[str], per_cmd_timeout: int = 6,
                      fail_fast: bool = True) -> List[Dict]:
        """Execute many commands over one resident session.

        Failures are explicit (ok=False + error code) instead of being
        embedded in the output. On a lost serial port the remaining commands
        are skipped immediately (the server reconnects and may retry)."""
        if not self.is_connected:
            return [{'command': c, 'output': 'Error: Not connected', 'ok': False,
                     'error': 'not_connected'} for c in commands]

        # a dead resident process is restarted once up front
        if not self._session_alive():
            self.start_session()

        outputs = []
        consecutive_empty = 0
        aborted = None
        for command in commands:
            if aborted:
                outputs.append({'command': command,
                                'output': f'Error: skipped ({aborted})',
                                'ok': False, 'error': aborted})
                continue
            r = self._session_execute(command, timeout=per_cmd_timeout)
            if r is None:
                # one restart attempt, then give up on this batch
                if not self.quiet:
                    print("⚠️ 串口会话无响应，正在重启会话...")
                self.stop_session()
                if self.start_session():
                    r = self._session_execute(command, timeout=per_cmd_timeout)
            if r is None:
                outputs.append({'command': command,
                                'output': 'Error: 串口会话无响应（设备可能未启动/已挂起）',
                                'ok': False, 'error': 'session_unresponsive'})
                aborted = 'session_unresponsive'
                continue
            if not r['ok']:
                detail = r.get('detail') or r['error']
                outputs.append({'command': command,
                                'output': f'❌ 串口连接断开: {detail}',
                                'ok': False, 'error': r['error']})
                if r['error'] == 'serial_closed':
                    aborted = 'serial_closed'
                elif fail_fast:
                    aborted = r['error']
                continue
            if r['output'].strip() == '':
                consecutive_empty += 1
                outputs.append({'command': command,
                                'output': 'Error: 无响应（空输出）',
                                'ok': False, 'error': 'empty_response'})
                if fail_fast and consecutive_empty >= 2:
                    if not self.quiet:
                        print("❌ 连续 2 条命令无响应，中止批处理（设备可能已挂起）")
                    aborted = 'device_unresponsive'
                continue
            consecutive_empty = 0
            cleaned = self._finish_response(r['output'], command,
                                            r['marker'])
            outputs.append({'command': command,
                            'output': cleaned,
                            'ok': True, 'error': None,
                            'prompt': self.device_prompt,
                            'cwd': self.device_cwd})
        return outputs

    # ---- interactive UX helpers -------------------------------------

    @staticmethod
    def _terminal_size():
        try:
            size = shutil.get_terminal_size(fallback=(80, 24))
            rows = size.lines if size.lines >= 10 else 24
            cols = size.columns if size.columns >= 20 else 80
            return rows, cols
        except Exception:
            return 24, 80

    def set_terminal_size(self, rows, cols):
        try:
            rows = max(10, min(int(rows), 200))
            cols = max(20, min(int(cols), 500))
        except (TypeError, ValueError):
            return
        changed = (rows != self.term_rows or cols != self.term_cols)
        self.term_rows, self.term_cols = rows, cols
        if (changed and self.shell_init and self.serial_state == 'connected'
                and self._session_alive()):
            try:
                self._session_execute(f"stty rows {rows} cols {cols}",
                                      timeout=3)
            except Exception:
                pass

    def _sync_terminal_size(self, server_mode=False):
        rows, cols = self._terminal_size()
        if rows == self.term_rows and cols == self.term_cols:
            return
        if server_mode:
            _server_request(['__WSLSERVER_RESIZE__'], timeout=5,
                            extra={'rows': rows, 'cols': cols})
            self.term_rows, self.term_cols = rows, cols
        else:
            self.set_terminal_size(rows, cols)

    def _ansi_raw(self, text, code):
        if not self.color_enabled:
            return text
        return f"\033[{code}m{text}\033[0m"

    def _ansi_prompt(self, text, code):
        if not self.color_enabled:
            return text
        # \001/\002 tell readline these bytes are zero-width
        return f"\001\033[{code}m\002{text}\001\033[0m\002"

    def _render_prompt(self, device_prompt=None):
        prompt = device_prompt or self.device_prompt
        if self.prompt_style == 'simple' or not prompt:
            if self.color_enabled and self.prompt_style != 'simple':
                return self._ansi_prompt('serial> ', '1;36')
            return 'serial> '
        prompt = prompt.strip()
        if not self.color_enabled:
            return prompt + ' '
        out = ''
        m = re.match(r'^(\d+\|)(.*)$', prompt)
        if m:
            out += self._ansi_prompt(m.group(1), '33')
            prompt = m.group(2)
        m = re.match(r'^(.*:)(/[^\s]*)(\s*)([#$])$', prompt)
        if m:
            out += m.group(1)
            out += self._ansi_prompt(m.group(2), '1;34')
            out += m.group(3)
            out += self._ansi_prompt(m.group(4),
                                     '32' if m.group(4) == '$' else '1;31')
            return out + ' '
        m = re.match(r'^(.*?)([#$])$', prompt)
        if m:
            out += m.group(1)
            out += self._ansi_prompt(m.group(2),
                                     '32' if m.group(2) == '$' else '1;31')
            return out + ' '
        return out + prompt + ' '

    def _load_history(self):
        if not READLINE:
            return
        try:
            readline.read_history_file(self.history_file)
        except Exception:
            pass
        try:
            readline.set_history_length(2000)
        except Exception:
            pass

    def _save_history(self):
        if not READLINE:
            return
        try:
            os.makedirs(os.path.dirname(self.history_file), exist_ok=True)
            readline.write_history_file(self.history_file)
        except Exception:
            pass

    @staticmethod
    def _history_length():
        try:
            return readline.get_current_history_length()
        except Exception:
            return 0

    @staticmethod
    def _record_history(line, before):
        if not READLINE or not line:
            return
        try:
            if readline.get_current_history_length() == before:
                readline.add_history(line)
        except Exception:
            pass

    def _print_history(self):
        if not READLINE:
            print("history is not available (readline missing)")
            return
        n = self._history_length()
        for i in range(1, n + 1):
            item = readline.get_history_item(i)
            if item is not None:
                print(f"{i:5d}  {item}")

    def _local_action(self, line: str) -> bool:
        s = line.strip()
        if s == 'clear':
            if sys.stdout.isatty():
                print('\033[2J\033[H', end='', flush=True)
            else:
                print()
            return True
        if s == 'history':
            self._print_history()
            return True
        if s == 'history -c':
            if READLINE:
                readline.clear_history()
            print("history cleared")
            return True
        return False

    def _expand_local_command(self, line: str) -> str:
        s = line
        if s in ('..', '...'):
            return 'cd ' + ('..' if s == '..' else '../..')
        for pattern, base in ((r'^ll(\s.*)?$', 'ls -l'),
                              (r'^la(\s.*)?$', 'ls -a'),
                              (r'^l(\s.*)?$', 'ls -CF')):
            m = re.match(pattern, s)
            if m:
                return base + (m.group(1) or '')
        return s

    def _prepare_interactive_command(self, line: str) -> str:
        s = self._expand_local_command(line)
        # add color only for interactive, non-piped ls output
        if (self.color_enabled and re.match(r'^ls(\s|$)', s) and
                '--color' not in s and not re.search(r'[|<>]', s)):
            s = 'ls --color=always' + s[2:]
        return s

    _LOGCAT_RE = re.compile(
        r'^(\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\.\d+)\s+(\d+)\s+(\d+)\s+'
        r'([VDIWEF])\s+([^:]+):(.*)$')
    _LOGCAT_TIME_RE = re.compile(
        r'^(\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\.\d+)\s+([VDIWEF])/'
        r'([^(]+)\(\s*(\d+)\):(.*)$')
    _KERNEL_RE = re.compile(r'^(\[\s*\d+\.\d+\])\s*(.*)$')
    _ERR_RE = re.compile(
        r'\b(?:error|err|fail(?:ed|ure)?|panic|oops|bug|denied|timeout|'
        r'timed out|crash|fatal|exception|reset)\b', re.I)
    _WARN_RE = re.compile(r'\b(?:warn(?:ing)?|deprecated)\b', re.I)

    @staticmethod
    def _looks_like_device_prompt(text: str) -> bool:
        s = re.sub(r'\x1b\[[0-9;?]*[ -/]*[@-~]', '', text or '').strip()
        if s in ('#', '$'):
            return True
        return bool(re.match(
            r'^(?:\d+\|)?(?:[A-Za-z0-9_.@-]+:)?/[^\s]*\s*[#$]$', s))

    def _format_output(self, text: str) -> str:
        """Interactive-only log highlighting: Android logcat levels and
        kernel/dmesg errors. Returns text unchanged when color is off or the
        line is not a recognized log format."""
        if not self.color_enabled or not text:
            return text
        level_color = {'V': '2;37', 'D': '36', 'I': '32',
                       'W': '33', 'E': '1;31', 'F': '1;35'}
        out = []
        for line in text.splitlines(keepends=True):
            body = line.rstrip('\r\n')
            nl = line[len(body):] if line != body else '\n'
            if not body:
                out.append(line)
                continue
            # already coloured by the device (e.g. ls/logcat with ANSI)
            if '\x1b[' in body:
                out.append(line)
                continue
            m = self._LOGCAT_RE.match(body)
            if m:
                ts, pid, tid, level, tag, msg = m.groups()
                colored = (f"\x1b[2m{ts}\x1b[0m"
                           f"{body[len(ts):m.start(4)]}"
                           f"\x1b[{level_color.get(level, '0')}m{level}"
                           f"\x1b[0m"
                           f"\x1b[1m{tag}\x1b[0m:{msg}")
                out.append(colored + nl)
                continue
            m = self._LOGCAT_TIME_RE.match(body)
            if m:
                ts, level, tag, pid, msg = m.groups()
                colored = (f"\x1b[2m{ts}\x1b[0m "
                           f"\x1b[{level_color.get(level, '0')}m{level}"
                           f"\x1b[0m/\x1b[1m{tag}\x1b[0m({pid}):{msg}")
                out.append(colored + nl)
                continue
            m = self._KERNEL_RE.match(body)
            if m:
                ts, msg = m.groups()
                if self._ERR_RE.search(msg):
                    msg = f"\x1b[1;31m{msg}\x1b[0m"
                elif self._WARN_RE.search(msg):
                    msg = f"\x1b[33m{msg}\x1b[0m"
                out.append(f"\x1b[2;37m{ts}\x1b[0m {msg}{nl}")
                continue
            if body.startswith('--------- beginning of'):
                out.append(f"\x1b[2m{body}\x1b[0m{nl}")
                continue
            out.append(line)
        return ''.join(out)

    @staticmethod
    def _is_streaming_command(line: str):
        """Return (is_stream, command) for real-time commands."""
        s = (line or '').strip()
        if s.startswith('stream '):
            return True, s[7:].strip()
        if re.match(r'^logcat(\s|$)', s):
            if re.search(r'(^|\s)(-d|-t|-c|-g|-G|-h|--help)(\s|$)', s):
                return False, ''
            return True, s
        if re.match(r'^dmesg(\s|$)', s) and re.search(
                r'(^|\s)(-w|--follow)(\s|$)', s):
            return True, s
        if re.match(r'^tail(\s|$)', s) and re.search(
                r'(^|\s)-[fF](\s|$)', s):
            return True, s
        return False, ''

    # ---- saved commands ------------------------------------------------

    def _load_saved_commands(self) -> List[str]:
        try:
            with open(self.saved_commands_file, 'r', encoding='utf-8') as f:
                data = json.load(f)
            if isinstance(data, list):
                return [str(x) for x in data if str(x).strip()]
        except Exception:
            pass
        return []

    def _write_saved_commands(self, commands: List[str]) -> bool:
        try:
            os.makedirs(os.path.dirname(self.saved_commands_file),
                        exist_ok=True)
            tmp = (f"{self.saved_commands_file}.{os.getpid()}."
                   f"{threading.get_ident()}.tmp")
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(commands, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.saved_commands_file)
            return True
        except Exception as e:
            print(f"⚠️ 保存命令失败: {e}")
            return False

    @staticmethod
    def _saved_help():
        print("""
💾 Saved commands
  save "命令"       保存一条命令，自动编号
  save              保存上一条实际执行的命令
  save ""           同 save（保存上一条）
  save list         列出已保存命令
  save run N        执行第 N 条
  save del N        删除第 N 条（自动重新编号）
  save clear        清空所有保存命令
  save -h           显示本帮助
        """.strip())

    def _handle_save_command(self, line: str, last_command: str = None):
        """Handle a local `save ...` command. Returns (handled, run_command)."""
        s = line.strip()
        if s != 'save' and not s.startswith('save '):
            return False, None
        args = s[4:].strip()

        if not args:
            if last_command:
                cmds = self._load_saved_commands()
                cmds.append(last_command)
                if self._write_saved_commands(cmds):
                    print(f"✅ 已保存 #{len(cmds)}（上一条命令）: "
                          f"{last_command}")
            else:
                self._saved_help()
            return True, None
        if args.lower() in ('-h', '--help', 'help'):
            self._saved_help()
            return True, None
        if args.lower() == 'list':
            cmds = self._load_saved_commands()
            if not cmds:
                print("(no saved commands)")
            else:
                print(f"💾 Saved commands ({self.saved_commands_file}):")
                for i, cmd in enumerate(cmds, 1):
                    print(f"{i:5d}  {cmd}")
            return True, None
        if args.lower() == 'clear':
            n = len(self._load_saved_commands())
            self._write_saved_commands([])
            print(f"✅ cleared {n} saved command(s)")
            return True, None

        low = args.lower()
        if (low == 'run' or low.startswith('run ') or low == 'del' or
                low.startswith('del ')) and args[0] not in ('"', "'"):
            parts = args.split()
            if len(parts) < 2:
                print("用法: save run N / save del N")
                return True, None
            try:
                n = int(parts[1])
            except ValueError:
                print(f"❌ 无效编号: {parts[1]}")
                return True, None
            cmds = self._load_saved_commands()
            if n < 1 or n > len(cmds):
                print(f"❌ 没有第 {n} 条命令（共 {len(cmds)} 条）")
                return True, None
            if parts[0].lower() == 'run':
                cmd = cmds[n - 1]
                print(f"▶ [{n}] {cmd}")
                return True, cmd
            removed = cmds.pop(n - 1)
            self._write_saved_commands(cmds)
            print(f"✅ 已删除 #{n}: {removed}")
            return True, None

        text = args
        if len(text) >= 2 and text[0] == text[-1] and text[0] in ('"', "'"):
            text = text[1:-1]
        if not text.strip():
            if last_command:
                text = last_command
            else:
                self._saved_help()
                return True, None
        cmds = self._load_saved_commands()
        cmds.append(text)
        if self._write_saved_commands(cmds):
            print(f"✅ 已保存 #{len(cmds)}: {text}")
        return True, None

    # ---- completion helpers -------------------------------------------

    def _saved_completion(self, line: str, text: str):
        """Completion for `save ...` (subcommands and saved numbers)."""
        if not re.match(r'^save(\s|$)', line):
            return None
        if re.match(r'^save\s+(run|del)\s+', line):
            cmds = self._load_saved_commands()
            return [str(i) for i in range(1, len(cmds) + 1)
                    if str(i).startswith(text)]
        if re.match(r'^save\s+\S*$', line):
            return [c for c in ('list', 'run', 'del', 'clear', '-h')
                    if c.startswith(text)]
        return None

    def _show_completion_menu(self, line: str, candidates: List[str]):
        """Print a paged candidate list (20 per page) and redraw the input."""
        total = len(candidates)
        if total <= 0:
            return
        page_size = 20
        pages = (total + page_size - 1) // page_size
        if self._completion_menu_key != line:
            self._completion_menu_key = line
            self._completion_menu_page = 0
        else:
            self._completion_menu_page = (self._completion_menu_page + 1) % pages
        page = self._completion_menu_page
        start = page * page_size
        end = min(start + page_size, total)
        print(f"\n📋 {total} 个候选（第 {page + 1}/{pages} 页）:")
        for item in candidates[start:end]:
            print(f"   {item}")
        if pages > 1:
            remaining = total - end
            if remaining > 0:
                print(f"   ... more ... 还有 {remaining} 个，"
                      "继续按 Tab 查看下一页")
            else:
                print("   ... more ... 已到最后一页，继续按 Tab 回到第一页")
        else:
            print("   （继续输入可缩小范围）")
        sys.stdout.write(self._current_display_prompt + line)
        sys.stdout.flush()

    def _completion_candidates(self, line: str, text: str, fetch):
        """Return completion candidates for the current token.

        Handles redirection targets (`echo 1 > /dev/`), general path tokens,
        command names and local `save` subcommands. `fetch(command)` runs a
        device command and returns its output (local mode) or None."""
        saved = self._saved_completion(line, text)
        if saved is not None:
            return saved

        redir = re.match(r'^((?:\d*)?(?:>>?|<<?))(.*)$', text)
        prefix = ''
        frag = text
        if redir and not redir.group(2).startswith('&'):
            prefix = redir.group(1)
            frag = redir.group(2)
        before = line[:-len(text)] if text and line.endswith(text) else line
        redirect_ctx = bool(re.search(
            r'(?:^|\s)(?:\d*)?(?:>>?|<<?)\s*$', before))
        command = (line.strip().split() or [''])[0]
        path_commands = {'cd', 'cat', 'ls', 'll', 'la', 'l', 'head', 'tail',
                         'grep', 'more', 'md5sum', 'chmod', 'rm', 'cp', 'mv',
                         'echo', 'touch', 'mkdir', 'stat', 'file', 'dd'}
        is_path = (bool(prefix) or redirect_ctx or
                   frag.startswith(('/','./','../','~')) or '/' in frag)
        if (not is_path and command in path_commands and
                before.strip() and not frag.startswith('-')):
            is_path = True

        if is_path:
            if not fetch:
                return []
            query = f"ls -1dp {shlex.quote(frag)}* 2>/dev/null | head -50"
            out = fetch(query) or ''
            candidates = []
            for ln in out.splitlines():
                c = ln.strip()
                if not c or c.startswith('Error'):
                    continue
                if c.startswith(frag):
                    candidates.append(prefix + c)
            return candidates

        # command names only at the start of the line
        if not before.strip():
            return ([c for c in self._BUILTIN_CMDS if c.startswith(text)]
                    if text else list(self._BUILTIN_CMDS))
        return []

    _BUILTIN_CMDS = ['help', 'uboot', 'reconnect', 'status', 'save', 'quit',
                     'exit', 'q', 'll ', 'la ', 'l ', '..', '...',
                     'clear', 'history ',
                     'stream ', 'logcat ', 'dmesg ',
                     'ls ', 'ps -A', 'pwd', 'date', 'uptime', 'df -h',
                     'free', 'dmesg ', 'logcat ', 'getprop ', 'cat ',
                     'cd ', 'echo ', 'head ', 'tail ', 'grep ', 'mount']

    def _complete(self, text, state):
        """readline completer with a paged candidate menu (20 per page)."""
        if state != 0:
            return None
        line = readline.get_line_buffer()
        if self._completion_cache_key != line:
            self._completion_cache_key = line
            try:
                self._completion_cache = self._completion_candidates(
                    line, text, self.execute_command)
            except Exception:
                self._completion_cache = []
        cands = self._completion_cache
        if len(cands) == 1:
            return cands[0]
        if len(cands) > 1:
            self._show_completion_menu(line, cands)
        return None

    def interactive_mode(self, server_mode=False):
        """Interactive command mode (server client or local resident session)."""
        if server_mode:
            return self._interactive_server()
        return self._interactive_local()

    @staticmethod
    def _print_server_status():
        st = _server_status(timeout=3)
        if st is None:
            print(f"❌ 服务器未运行或无响应  (socket: {SOCKET_PATH})")
            print(f"   原因: {_LAST_CLIENT_ERROR or '未知'}")
            print("   可运行: wsl-serial --server-start")
            return
        state = st.get('state')
        icon = {'connected': '✅', 'connecting': '🔄',
                'reconnecting': '🔄'}.get(state, '❌')
        label = f"{icon} {_state_text(state)}"
        print("📡 服务器状态")
        print(f"   串口    : {st.get('port')} @ {st.get('baud')}")
        print(f"   状态    : {label}")
        if state != 'connected' and st.get('last_error'):
            print(f"   最后错误: {st.get('last_error')}")
        if st.get('reconnect_attempts'):
            print(f"   重连次数: {st.get('reconnect_attempts')}")
        if st.get('reconnects_total'):
            last = st.get('last_reconnect_at')
            when = (time.strftime('%H:%M:%S', time.localtime(last))
                    if last else 'unknown')
            print(f"   累计自动重连: {st.get('reconnects_total')} 次"
                  f"（最近 {when}）")
        if st.get('connected_for') is not None:
            print(f"   已连接  : {st.get('connected_for')}s")
        prompt = st.get('prompt') or '-'
        print(f"   提示符  : {prompt}")
        print(f"   终端    : {st.get('term_cols')}x{st.get('term_rows')}"
              f"  (设备初始化: {'on' if st.get('shell_init') else 'off'})")
        print(f"   进程    : PID {st.get('pid')}, uptime {st.get('uptime')}s")
        print(f"   日志    : {st.get('log')}")

    def _interactive_server(self):
        print(f"🎮 Interactive mode (server client on {SOCKET_PATH})")
        print("Type 'quit' to exit, 'help' for commands, 'uboot' for U-Boot commands")
        print("Commands: status (连接状态), reconnect (立即重连串口)")
        print("⚡ Fast response via server mode")

        if READLINE:
            completion_cache = {'key': None, 'results': []}

            def server_complete(text, state):
                if state != 0:
                    return None
                line = readline.get_line_buffer()
                if completion_cache['key'] != line:
                    completion_cache['key'] = line

                    def fetch(cmd):
                        res = _client_request([cmd], timeout=15)
                        if res and len(res) > 0 and res[0].get('ok'):
                            return res[0].get('output') or ''
                        return ''

                    try:
                        completion_cache['results'] = \
                            self._completion_candidates(line, text, fetch)
                    except Exception:
                        completion_cache['results'] = []
                cands = completion_cache['results']
                if len(cands) == 1:
                    return cands[0]
                if len(cands) > 1:
                    self._show_completion_menu(line, cands)
                return None

            readline.set_completer(server_complete)
            readline.set_completer_delims(' \t\n')
            # bash-like: complete the common prefix first, list on second Tab
            readline.parse_and_bind('tab: complete')
            readline.parse_and_bind('set show-all-if-ambiguous off')
            readline.parse_and_bind('set bell-style none')
            try:
                readline.parse_and_bind('set completion-ignore-case on')
            except Exception:
                pass
            print("⌨️  Tab completion enabled (bash-like)")
        else:
            print("⚠️ readline not available, completion disabled")

        print("-" * 55)
        self._load_history()

        last_state = {'value': None}

        def refresh_status(announce=True):
            st = _server_status(timeout=2)
            if st is None:
                return None
            if st.get('prompt'):
                self.device_prompt = st['prompt']
            if st.get('cwd'):
                self.device_cwd = st['cwd']
            state = st.get('state')
            if announce and state != last_state['value']:
                if state == 'connected':
                    print(f"✅ 串口已连接: {st.get('port')} @ "
                          f"{st.get('baud')}")
                else:
                    err = st.get('last_error') or '串口未连接'
                    print(f"⚠️ 串口未连接: {err}")
                    print("   🔄 服务器正在后台自动重连；"
                          "输入 status 查看详情，reconnect 立即重试")
                last_state['value'] = state
            return st

        st = refresh_status()
        if st:
            if st.get('term_rows'):
                self.term_rows = st['term_rows']
            if st.get('term_cols'):
                self.term_cols = st['term_cols']
        self._sync_terminal_size(server_mode=True)
        last_state['value'] = None if st is None else last_state['value']

        forced_command = None
        last_command = None
        try:
            while True:
                try:
                    self._sync_terminal_size(server_mode=True)
                    refresh_status()
                    if forced_command is not None:
                        user_input = forced_command
                        forced_command = None
                    else:
                        prompt = self._render_prompt()
                        self._current_prompt = prompt
                        self._current_display_prompt = (
                            prompt.replace('\001', '').replace('\002', ''))
                        before = self._history_length()
                        user_input = input(prompt).strip()
                        self._record_history(user_input, before)

                    if user_input.lower() in ['quit', 'exit', 'q']:
                        break
                    if user_input == 'save' or user_input.startswith('save '):
                        handled, run_cmd = self._handle_save_command(
                            user_input, last_command)
                        if handled:
                            if run_cmd is not None:
                                forced_command = run_cmd
                            continue
                    if self._local_action(user_input):
                        continue
                    if user_input.lower() == 'help':
                        self._show_help()
                    elif user_input.lower() == 'uboot':
                        self._show_uboot_help()
                    elif user_input.lower() == 'status':
                        self._print_server_status()
                    elif user_input.lower() == 'reconnect':
                        print("🔄 正在重连串口（最多 10 秒；失败后后台仍会继续重试）...")
                        resp = _server_request(['__WSLSERVER_RECONNECT__'],
                                               timeout=35)
                        if resp and resp.get('results'):
                            print(resp['results'][0].get('output') or '')
                        else:
                            print(f"❌ 无法连接服务器: "
                                  f"{_LAST_CLIENT_ERROR or '未知错误'}")
                            if not _socket_alive():
                                print("🔄 服务器已断开，正在自动重启...")
                                if _ensure_server():
                                    print("✅ 服务器已重启，正在后台连接串口")
                                else:
                                    print("❌ 服务器重启失败，请检查设备后重试")
                        last_state['value'] = None
                    elif user_input:
                        last_command = user_input
                        cmd = self._prepare_interactive_command(user_input)
                        is_stream, stream_cmd = self._is_streaming_command(cmd)
                        if is_stream:
                            print("▶ 实时输出中，按 Ctrl-C 停止...",
                                  flush=True)
                            printer = _StreamPrinter(self)
                            resp = _client_stream(stream_cmd, printer.feed)
                            printer.flush()
                            if printer.prompt:
                                self.device_prompt = printer.prompt
                            if printer.cwd:
                                self.device_cwd = printer.cwd
                            print()
                            if resp is None:
                                print(f"❌ 实时输出失败: "
                                      f"{_LAST_CLIENT_ERROR or '未知错误'}")
                                if not _socket_alive() and _ensure_server():
                                    print("✅ 服务器已重启")
                            elif not resp.get('ok', True):
                                print("❌ 实时命令结束（串口未连接）")
                            last_state['value'] = None
                            continue
                        results = _client_request([cmd], timeout=20,
                                                  interruptible=True)
                        if results is None:
                            err = _LAST_CLIENT_ERROR
                            if not _socket_alive():
                                print("⚠️ 服务器已断开，正在自动重启...")
                                if _ensure_server():
                                    print("✅ 服务器已重启，重试命令...")
                                    results = _client_request(
                                        [cmd], timeout=20, interruptible=True)
                                else:
                                    print("❌ 服务器重启失败，请检查设备/端口")
                            if results is None:
                                print(f"❌ 请求失败: "
                                      f"{err or _LAST_CLIENT_ERROR or '未知错误'}")
                                last_state['value'] = None
                                continue
                        r = results[0] if results else None
                        if r and r.get('prompt'):
                            self.device_prompt = r['prompt']
                        if r and r.get('cwd'):
                            self.device_cwd = r['cwd']
                        if r and r.get('ok'):
                            out = r.get('output') or ''
                            if out.strip():
                                sys.stdout.write(self._format_output(out))
                                if not out.endswith('\n'):
                                    sys.stdout.write('\n')
                                sys.stdout.flush()
                            else:
                                print("(ok, no output)")
                            last_state['value'] = 'connected'
                        else:
                            msg = ((r or {}).get('output') or
                                   _LAST_CLIENT_ERROR or '未知错误')
                            print(msg if str(msg).startswith('❌')
                                  else f"❌ {msg}")
                            last_state['value'] = None
                    # empty input: just continue
                except KeyboardInterrupt:
                    # prompt-level Ctrl-C: cancel the line, never exit the tool
                    print()
                    continue
                except EOFError:
                    print("\n👋 Goodbye!")
                    break
        finally:
            self._save_history()

    def _interactive_local(self):
        """Interactive mode with a locally owned resident serial session."""
        if not self.is_connected:
            print("❌ Not connected to device")
            return

        if READLINE:
            readline.set_completer(self._complete)
            readline.set_completer_delims(' \t\n')
            readline.parse_and_bind('tab: complete')
            readline.parse_and_bind('set show-all-if-ambiguous off')
            readline.parse_and_bind('set bell-style none')
            try:
                readline.parse_and_bind('set completion-ignore-case on')
            except Exception:
                pass
            print("⌨️  Tab completion enabled (bash-like)")
        else:
            print("⚠️ readline not available, completion disabled")

        print(f"🎮 Interactive mode on {self.port} @ {self.baudrate}")
        print("Type 'quit' to exit, 'help' for commands, 'uboot' for U-Boot commands")
        print("Commands: status (连接状态), reconnect (重新打开串口)")
        print("-" * 55)
        self._load_history()
        self._sync_terminal_size(server_mode=False)

        forced_command = None
        last_command = None
        try:
            while True:
                try:
                    self._sync_terminal_size(server_mode=False)
                    if forced_command is not None:
                        user_input = forced_command
                        forced_command = None
                    else:
                        prompt = self._render_prompt()
                        self._current_prompt = prompt
                        self._current_display_prompt = (
                            prompt.replace('\001', '').replace('\002', ''))
                        before = self._history_length()
                        user_input = input(prompt).strip()
                        self._record_history(user_input, before)

                    if user_input.lower() in ['quit', 'exit', 'q']:
                        break
                    if user_input == 'save' or user_input.startswith('save '):
                        handled, run_cmd = self._handle_save_command(
                            user_input, last_command)
                        if handled:
                            if run_cmd is not None:
                                forced_command = run_cmd
                            continue
                    if self._local_action(user_input):
                        continue
                    if user_input.lower() == 'help':
                        self._show_help()
                    elif user_input.lower() == 'uboot':
                        self._show_uboot_help()
                    elif user_input.lower() == 'status':
                        print(f"🔌 串口: {self.port} @ {self.baudrate}")
                        print(f"   状态: {self.serial_state}")
                        if self.last_error:
                            print(f"   最后错误: {self.last_error}")
                        print(f"   重连次数: {self.reconnect_attempts}")
                    elif user_input.lower() == 'reconnect':
                        self.reconnect(timeout=30, announce=True)
                    elif user_input:
                        last_command = user_input
                        cmd = self._prepare_interactive_command(user_input)
                        is_stream, stream_cmd = self._is_streaming_command(cmd)
                        if is_stream:
                            print("▶ 实时输出中，按 Ctrl-C 停止...",
                                  flush=True)
                            printer = _StreamPrinter(self)
                            ok = self.stream_command(stream_cmd, printer.feed)
                            printer.flush()
                            if printer.prompt:
                                self.device_prompt = printer.prompt
                            if printer.cwd:
                                self.device_cwd = printer.cwd
                            print()
                            if not ok:
                                print(f"❌ 实时输出失败: "
                                      f"{self.last_error or '未知错误'}")
                            continue
                        result = self.execute_command(cmd)
                        if result is None:
                            print("⚠️ 无响应 —— 设备 shell 未应答；"
                                  "重启板子或输入 reconnect")
                        elif str(result).startswith('Error'):
                            print(f"❌ {result}")
                        elif str(result).strip():
                            sys.stdout.write(self._format_output(str(result)))
                            if not str(result).endswith('\n'):
                                sys.stdout.write('\n')
                            sys.stdout.flush()
                        else:
                            print("(ok, no output)")
                except KeyboardInterrupt:
                    print()
                    continue
                except EOFError:
                    print("\n👋 Goodbye!")
                    break
        finally:
            self._save_history()

    def _show_help(self):
        """Show common commands"""
        help_text = """
📱 Common Commands (⚡ = optimized):

  Android/Linux Commands:
  ⚡ ls                         # List files
  ⚡ ps -A                      # List processes
  ⚡ pwd                        # Current directory
  ⚡ date                       # Current date/time
  ⚡ uptime                     # System uptime
  ⚡ df -h                      # Disk usage
  ⚡ free                       # Memory usage
  dmesg | tail -10             # Recent kernel messages
  logcat -d | tail -10         # Application logs
  getprop ro.product.model     # Device model
  cat /proc/meminfo | head -5  # Memory details

  Saved commands:
  save "命令"                  # 收藏命令，自动编号
  save list / run N / del N    # 列出 / 执行第 N 条 / 删除
  save -h                      # 完整用法
  save                         # 保存上一条实际执行的命令

  Session:
  status                       # 查看串口连接状态/自动重连进度
  reconnect                    # 立即重新打开串口（设备重启/换口后）
  ll / la / l                  # ls -l / ls -a / ls -CF（本地快捷命令）
  .. / ...                     # cd .. / cd ../..
  clear / history              # 本地清屏 / 查看历史
  logcat / dmesg -w / tail -f  # 实时流式输出（Ctrl-C 停止）
  stream <cmd>                 # 强制以实时流模式运行命令
  Ctrl-C                       # 提示符下取消输入；命令/实时输出中中断设备命令
  quit                         # 退出 (Ctrl-D 也可以)

  Tab: 单候选直接补全；多候选每页列出 20 个，继续 Tab 翻下一页；
       支持 echo 1 > /dev/<Tab> 等重定向/路径补全。
  Colors: ls 文件类型、logcat 级别、dmesg 错误/警告会自动着色；
          --no-color 可关闭（NO_COLOR 环境变量不会影响本工具）。

  Type 'uboot' for U-Boot commands
        """
        print(help_text)

    def _show_uboot_help(self):
        """Show U-Boot commands"""
        uboot_help = """
🔧 U-Boot Commands:

  Environment Variables:
  printenv                     # Show all variables
  setenv bootargs 'args'       # Set boot arguments
  saveenv                      # Save environment

  Memory Operations:
  md 0x280000                  # Display memory
  mw 0x280000 0x12345678       # Write memory
  cp 0x280000 0x300000 0x1000  # Copy memory

  Storage Operations:
  mmc list                     # List MMC devices
  mmc part                     # Show partitions
  sf probe                     # Probe SPI flash

  Boot Operations:
  boot                         # Start kernel
  bootm 0x280000              # Boot from memory
  reset                       # Reset system
        """
        print(uboot_help)

    def cleanup(self):
        """Clean up resources"""
        self.is_connected = False
        self.stop_session()
        try:
            shutil.rmtree(self.temp_dir)
        except:
            pass


# ---------------- Client/Server mode ----------------
# A daemon server holds the COM port exclusively (kills the "port busy"
# problem and per-invocation PowerShell startup). Clients talk to it over a
# Unix socket with a tiny JSON-line protocol.

SOCKET_PATH = os.path.expanduser(
    os.environ.get('WSL_SERIAL_SOCKET') or '~/.wsl-serial/wsl-serial.sock')
# the server binds the socket before touching the serial port, so this only
# has to cover Python startup. Serial connection happens in the background.
SERVER_START_TIMEOUT = float(
    os.environ.get('WSL_SERIAL_SERVER_START_TIMEOUT', '20'))

_LAST_CLIENT_ERROR = None


def _socket_alive(path: str = None) -> bool:
    path = path or SOCKET_PATH
    if not os.path.exists(path):
        return False
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(2)
        s.connect(path)
        s.close()
        return True
    except Exception:
        return False


def force_release_port(port: str) -> dict:
    """Force release a COM port by killing processes holding it via Windows PowerShell.
    Returns {'success': bool, 'killed_processes': list, 'error': str}.

    Note: This function requires Windows PowerShell to be accessible from WSL.
    It finds processes with Serial/TTY DLLs loaded and kills them to release the port.
    It also kills wsl_serial processes in WSL that may be holding the port.
    """
    killed = []
    errors = []

    # Step 1: stop our own server processes (most common case). Match both
    # wsl_serial.py and the installed wsl-serial symlink, and never touch the
    # current process (the old pkill patterns could kill unrelated clients).
    try:
        for pid in _stop_server_processes():
            killed.append({'pid': pid, 'name': 'wsl-serial --server'})
    except Exception as e:
        errors.append(f'Failed to stop wsl-serial server in WSL: {e}')

    # Step 2: Try to kill Windows processes with Serial/TTY modules
    try:
        ps_script = '''
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$processes = Get-Process | Where-Object {
    try {
        $modules = $_.Modules
        foreach ($mod in $modules) {
            if ($mod.FileName -like "*Serial*" -or $mod.FileName -like "*tty*") {
                $_
                break
            }
        }
    } catch {}
}

$result = @()
foreach ($proc in $processes) {
    $result += @{
        PID = $proc.Id
        Name = $proc.ProcessName
        Path = $proc.Path
    }
}

if ($result.Count -gt 0) {
    $result | ConvertTo-Json -Depth 2
} else {
    "[]"
}
        '''.strip()

        result = subprocess.run(
            [POWERSHELL, '-Command', ps_script],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
            encoding='utf-8',
            errors='replace',
            timeout=30
        )

        if result.returncode == 0 and result.stdout.strip():
            output = result.stdout.strip()
            if output.startswith('\ufeff'):
                output = output[1:]

            try:
                processes = json.loads(output)
                if isinstance(processes, dict):
                    processes = [processes]

                for proc_info in processes:
                    pid = proc_info.get('PID')
                    name = proc_info.get('Name')
                    if pid:
                        try:
                            subprocess.run(['/mnt/c/Windows/System32/taskkill.exe', '/F', '/PID', str(pid)],
                                         capture_output=True, timeout=5)
                            killed.append({'pid': pid, 'name': f'{name} (Windows)'})
                        except Exception as e:
                            errors.append(f'Failed to kill Windows process {pid}: {e}')
            except json.JSONDecodeError as e:
                errors.append(f'Failed to parse PowerShell output: {e}')
        else:
            errors.append(f'PowerShell returned non-zero or empty output (code: {result.returncode})')
    except subprocess.TimeoutExpired:
        errors.append('Timeout while querying processes (PowerShell may be slow or inaccessible)')
    except Exception as e:
        errors.append(f'PowerShell error: {e}')

    # Return result
    return {
        'success': len(killed) > 0,
        'killed_processes': killed,
        'error': '; '.join(errors) if errors else None
    }


def _pid_alive(pid: int) -> bool:
    """True only for a live (non-zombie) process."""
    try:
        with open(f'/proc/{pid}/stat', 'r') as f:
            stat = f.read()
        # state is the field after the (possibly spaced) command name
        state = stat.rsplit(')', 1)[1].split()[0]
        return state != 'Z'
    except OSError:
        return False


def _pid_uses_current_socket(pid: int) -> bool:
    """Check (via /proc/<pid>/environ) that a server belongs to this HOME /
    socket. Prevents --server-stop from killing a server of another user or
    another test sandbox."""
    try:
        with open(f'/proc/{pid}/environ', 'rb') as f:
            raw = f.read()
    except OSError:
        return True  # cannot inspect -> keep the old permissive behaviour
    env = {}
    for item in raw.split(b'\0'):
        if b'=' in item:
            key, value = item.split(b'=', 1)
            env[key.decode('utf-8', 'replace')] = value.decode('utf-8',
                                                               'replace')
    custom = (env.get('WSL_SERIAL_SOCKET') or '').strip()
    if custom:
        sock = os.path.expanduser(custom)
    else:
        home = env.get('HOME')
        if not home:
            return True
        sock = os.path.join(home, '.wsl-serial', 'wsl-serial.sock')
    return os.path.abspath(sock) == os.path.abspath(SOCKET_PATH)


def _pid_is_server(pid: int) -> bool:
    """True only for a real wsl-serial server process (exact --server arg)
    that owns the socket used by the current invocation."""
    if pid == os.getpid():
        return False
    try:
        with open(f'/proc/{pid}/cmdline', 'rb') as f:
            raw = f.read()
    except OSError:
        return False
    args = [a.decode('utf-8', 'replace') for a in raw.split(b'\0') if a]
    if '--server' not in args:
        return False
    names = [os.path.basename(a) for a in args]
    if not (any(a.endswith('wsl_serial.py') or a.endswith('wsl-serial')
                for a in args) or
            any(n in ('wsl_serial.py', 'wsl-serial') for n in names)):
        return False
    return _pid_uses_current_socket(pid)


def _find_server_pids() -> List[int]:
    """Find wsl-serial *server* processes, regardless of whether the tool was
    invoked as wsl_serial.py, wsl-serial (installed symlink) or via python."""
    me = os.getpid()
    found = []
    try:
        for entry in os.listdir('/proc'):
            if not entry.isdigit():
                continue
            pid = int(entry)
            if pid == me:
                continue
            if _pid_is_server(pid):
                found.append(pid)
    except Exception:
        pass
    if found:
        return sorted(set(found))
    # /proc unavailable: fall back to pgrep. Anchor the pattern so that
    # '--server-stop' / '--server-start' and the shell command line that
    # contains them are never mistaken for a server.
    for pattern in (r'wsl_serial\.py --server$', r'wsl-serial --server$'):
        try:
            r = subprocess.run(['pgrep', '-f', pattern],
                               capture_output=True, text=True, timeout=5)
            if r.returncode == 0:
                for line in r.stdout.split():
                    try:
                        pid = int(line)
                    except ValueError:
                        continue
                    if pid != me and _pid_is_server(pid):
                        found.append(pid)
        except Exception:
            pass
    return sorted(set(found))


def _stop_server_processes(timeout: float = 6.0) -> List[int]:
    """Terminate only wsl-serial server processes (never the current client)."""
    pids = [p for p in _find_server_pids() if _pid_is_server(p)]
    alive = set(pids)
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            alive.discard(pid)
    deadline = time.time() + timeout
    while alive and time.time() < deadline:
        alive = {p for p in alive if _pid_alive(p)}
        if alive:
            time.sleep(0.15)
    for pid in alive:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    return pids


def _read_server_status_file() -> Optional[dict]:
    try:
        with open(_server_status_path(), 'r', encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _server_log_tail(max_chars: int = 1200) -> str:
    path = _server_log_path()
    try:
        with open(path, 'r', encoding='utf-8', errors='replace') as f:
            data = f.read()
        return data[-max_chars:].strip()
    except Exception:
        return ''


def _state_text(state: str) -> str:
    return {'connected': '已连接',
            'connecting': '正在连接',
            'reconnecting': '自动重连中',
            'disconnected': '未连接'}.get(state or '', state or '未知')


def _server_request(commands, timeout: float = 60.0, extra: dict = None,
                    interruptible: bool = False):
    """One JSON-line request to the server. Returns the decoded response dict
    (which always carries a 'status' snapshot) or None on failure.
    Sets the global _LAST_CLIENT_ERROR with a human-readable reason."""
    global _LAST_CLIENT_ERROR
    _LAST_CLIENT_ERROR = None
    sock = None
    try:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        # control requests answer immediately; command batches may spend
        # `timeout` per command plus reconnect time
        control = commands in (['__WSLSERVER_STATUS__'],
                               ['__WSLSERVER_STOP__'],
                               ['__WSLSERVER_RECONNECT__'],
                               ['__WSLSERVER_RESIZE__'],
                               ['__WSLSERVER_INTERRUPT__'])
        total = (timeout + 6) if control else \
            (timeout * max(1, len(commands)) + 20)
        sock.settimeout(total)
        sock.connect(SOCKET_PATH)
        payload = {'commands': commands, 'timeout': timeout}
        if extra:
            payload.update(extra)
        sock.sendall((json.dumps(payload) + '\n').encode('utf-8'))
        buf = b''
        while b'\n' not in buf:
            try:
                chunk = sock.recv(65536)
            except KeyboardInterrupt:
                if not interruptible:
                    raise
                if _send_interrupt_request():
                    print("\n⏹ 已发送 Ctrl-C，等待设备返回...", flush=True)
                else:
                    print("\n⚠️ 中断请求发送失败（服务器可能已断开）", flush=True)
                continue
            if not chunk:
                break
            buf += chunk
        if not buf:
            _LAST_CLIENT_ERROR = '服务器关闭了连接（无响应）'
            return None
        line = buf.split(b'\n')[0].decode('utf-8', errors='replace')
        resp = json.loads(line)
        if not isinstance(resp, dict):
            _LAST_CLIENT_ERROR = '服务器响应格式错误'
            return None
        return resp
    except socket.timeout:
        _LAST_CLIENT_ERROR = '请求超时（服务器忙或设备无响应）'
        return None
    except (FileNotFoundError, ConnectionRefusedError, ConnectionResetError):
        _LAST_CLIENT_ERROR = '服务器未运行'
        return None
    except Exception as e:
        _LAST_CLIENT_ERROR = f'无法连接服务器: {e}'
        return None
    finally:
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass


def _send_interrupt_request() -> bool:
    """Send a Ctrl-C control request without disturbing caller error state."""
    global _LAST_CLIENT_ERROR
    saved = _LAST_CLIENT_ERROR
    resp = _server_request(['__WSLSERVER_INTERRUPT__'], timeout=3)
    ok = bool(resp and resp.get('results') and
              resp['results'][0].get('ok'))
    _LAST_CLIENT_ERROR = saved
    return ok


def _client_request(commands, timeout=60.0, interruptible=False):
    """Send commands to the server. Returns list of {command, output, ok}
    dicts, or None if server unreachable."""
    resp = _server_request(commands, timeout=timeout,
                           interruptible=interruptible)
    if resp is None:
        return None
    results = resp.get('results')
    return results if isinstance(results, list) else None


class _StreamPrinter:
    """Line-buffered printer for real-time device output."""

    def __init__(self, tool):
        self.tool = tool
        self.buf = ''
        self.prompt = None
        self.cwd = None

    def feed(self, text: str):
        text = text.replace('\r\n', '\n').replace('\r', '\n')
        self.buf += text
        while '\n' in self.buf:
            line, self.buf = self.buf.split('\n', 1)
            self._emit(line)

    def _emit(self, line: str):
        if self.tool._looks_like_device_prompt(line):
            prompt, cwd = self.tool._extract_prompt(line)
            if prompt:
                self.prompt = prompt
            if cwd:
                self.cwd = cwd
            return
        out = self.tool._format_output(line + '\n')
        sys.stdout.write(out)
        sys.stdout.flush()

    def flush(self):
        if self.buf:
            self._emit(self.buf)
            self.buf = ''


def _client_stream(command: str, on_chunk):
    """Request a real-time stream from the server and feed chunks to
    on_chunk. Returns the final {'done': True, ...} dict or None."""
    global _LAST_CLIENT_ERROR
    _LAST_CLIENT_ERROR = None
    sock = None
    try:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(None)
        sock.connect(SOCKET_PATH)
        sock.sendall((json.dumps({'commands': [command],
                                  'stream': True}) + '\n').encode('utf-8'))
        buf = b''
        while True:
            try:
                chunk = sock.recv(65536)
            except KeyboardInterrupt:
                if _send_interrupt_request():
                    print("\n⏹ 已发送 Ctrl-C，正在停止实时输出...",
                          flush=True)
                else:
                    print("\n⚠️ 中断请求发送失败（服务器可能已断开）",
                          flush=True)
                continue
            if not chunk:
                break
            buf += chunk
            while b'\n' in buf:
                line, buf = buf.split(b'\n', 1)
                if not line.strip():
                    continue
                try:
                    obj = json.loads(line.decode('utf-8', errors='replace'))
                except Exception:
                    continue
                if obj.get('chunk'):
                    try:
                        text = base64.b64decode(obj['chunk']).decode(
                            'utf-8', errors='replace')
                    except Exception:
                        continue
                    on_chunk(text)
                if obj.get('done'):
                    return obj
        _LAST_CLIENT_ERROR = '实时输出连接已断开'
        return None
    except socket.timeout:
        _LAST_CLIENT_ERROR = '实时输出超时'
        return None
    except (FileNotFoundError, ConnectionRefusedError, ConnectionResetError):
        _LAST_CLIENT_ERROR = '服务器未运行'
        return None
    except Exception as e:
        _LAST_CLIENT_ERROR = f'实时输出失败: {e}'
        return None
    finally:
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass


def _server_status(timeout: float = 3.0) -> Optional[dict]:
    """Fetch the server's connection/health snapshot, or None if unreachable."""
    resp = _server_request(['__WSLSERVER_STATUS__'], timeout=timeout)
    if not resp:
        return None
    status = resp.get('status')
    if isinstance(status, dict):
        return status
    # old server: status was not included in responses
    results = resp.get('results') or []
    if results and results[0].get('ok'):
        try:
            return json.loads(results[0].get('output') or '{}')
        except Exception:
            return None
    return None


def _wait_connected(timeout: float = REQUEST_RECONNECT_WAIT) -> Optional[dict]:
    """Poll until the server reports its serial port is connected."""
    deadline = time.time() + timeout
    status = None
    while time.time() < deadline:
        status = _server_status(timeout=2)
        if status and status.get('state') == 'connected':
            return status
        time.sleep(0.3)
    return status


def _print_spawn_failure(proc_pid: int = None):
    status = _read_server_status_file()
    reason = None
    if status and (proc_pid is None or status.get('pid') == proc_pid):
        reason = status.get('last_error') or status.get('state')
    if reason:
        print(f"❌ 串口服务启动失败: {reason}")
    else:
        print("❌ 串口服务启动失败（无法连接串口或服务器进程异常退出）")
    tail = _server_log_tail()
    if tail:
        print(f"   服务器日志 ({_server_log_path()}):")
        for line in tail.splitlines()[-8:]:
            print(f"   | {line}")
    print("   排查建议:")
    print("   - 确认设备已连接，端口号正确: wsl-serial -d")
    print("   - 关闭占用串口的程序，或运行: wsl-serial --force-release-port "
          f"{_configured_port()}")
    print("   - 查看详细日志: wsl-serial --server-health")


def _spawn_server(verbose: bool = True) -> bool:
    """Start the server as a detached background process and wait until its
    socket is accepting clients."""
    if _socket_alive():
        # a live socket that does not answer is a hung server, not a success
        return _server_status(timeout=2) is not None
    os.makedirs(_state_dir(), exist_ok=True)
    # remove a stale socket left behind by a crashed server
    if os.path.exists(SOCKET_PATH):
        try:
            os.unlink(SOCKET_PATH)
        except OSError:
            pass
    log_path = _server_log_path()
    try:
        if os.path.getsize(log_path) > 2 * 1024 * 1024:
            os.replace(log_path, log_path + '.1')
    except OSError:
        pass
    try:
        logf = open(log_path, 'a', encoding='utf-8')
        logf.write(f"\n--- spawn server {time.strftime('%Y-%m-%d %H:%M:%S')} ---\n")
        logf.flush()
        proc = subprocess.Popen(
            [sys.executable, os.path.abspath(__file__), '--server'],
            stdin=subprocess.DEVNULL, stdout=logf, stderr=logf,
            start_new_session=True, close_fds=True)
        logf.close()
    except Exception as e:
        if verbose:
            print(f"❌ 无法启动串口服务: {e}")
        return False

    deadline = time.time() + SERVER_START_TIMEOUT
    while time.time() < deadline:
        if _socket_alive():
            # make sure it is our new server and that it answers
            if _server_status(timeout=2) is not None:
                return True
        rc = proc.poll()
        if rc is not None:
            if verbose:
                _print_spawn_failure(proc.pid)
            return False
        time.sleep(0.2)

    try:
        proc.kill()
    except Exception:
        pass
    if verbose:
        print(f"❌ 串口服务在 {SERVER_START_TIMEOUT:.0f}s 内未就绪（进程可能卡住）")
        _print_spawn_failure(proc.pid)
    return False


def _restart_server(verbose: bool = True) -> bool:
    """Stop any existing server and start a fresh one."""
    stopped = _stop_server_processes()
    try:
        if os.path.exists(SOCKET_PATH):
            os.unlink(SOCKET_PATH)
    except OSError:
        pass
    if verbose and stopped:
        print(f"🛑 已停止旧服务器 (PID {', '.join(map(str, stopped))})")
    return _spawn_server(verbose=verbose)


def _ensure_server(verbose: bool = True) -> bool:
    """Make sure a responsive server is available, restarting it if needed."""
    if _socket_alive():
        if _server_status(timeout=2) is not None:
            return True
        if verbose:
            print("⚠️ 服务器 socket 存在但无响应，正在重启服务器...")
        return _restart_server(verbose=verbose)
    return _spawn_server(verbose=verbose)


def run_server():
    """Server main loop: own the serial port, auto-reconnect it, and serve
    client requests over the Unix socket."""
    tool = WSLSerial()
    tool.quiet = True
    tool.port = tool.config.get('DEFAULT', 'port')
    tool.baudrate = tool.config.getint('DEFAULT', 'baudrate')
    tool.serial_state = 'connecting'
    os.makedirs(_state_dir(), exist_ok=True)

    # In daemon mode stdout already *is* server.log (set up by _spawn_server);
    # for a foreground/tty server we append to the log ourselves.
    stdout_is_tty = sys.stdout.isatty()
    log_fp = None
    if stdout_is_tty:
        try:
            log_fp = open(_server_log_path(), 'a', encoding='utf-8',
                          buffering=1)
        except Exception:
            pass

    def log(msg: str):
        line = f"[{time.strftime('%H:%M:%S')}] {msg}"
        print(line, flush=True)
        # When spawned as a daemon stdout already *is* the log file, so only
        # write it ourselves for a foreground/tty server (avoids duplicates).
        if log_fp is not None and stdout_is_tty:
            try:
                log_fp.write(line + '\n')
                log_fp.flush()
            except Exception:
                pass

    stop_event = threading.Event()
    serial_lock = threading.Lock()   # one user of the resident session at a time
    status_lock = threading.Lock()
    started_at = time.time()

    def status_snapshot() -> dict:
        with status_lock:
            state = tool.serial_state
            # between attempts reconnect_once sets 'connecting'; report the
            # more useful 'reconnecting' once at least one attempt has failed
            if state == 'connecting' and tool.last_error:
                state = 'reconnecting'
            return {
                'pid': os.getpid(),
                'state': state,
                'port': tool.port,
                'baud': tool.baudrate,
                'last_error': tool.last_error,
                'reconnect_attempts': tool.reconnect_attempts,
                'reconnects_total': tool.reconnect_count,
                'last_reconnect_at': tool.last_reconnect_at,
                'connected_at': tool.connected_at,
                'connected_for': (round(time.time() - tool.connected_at, 1)
                                  if tool.connected_at and
                                  tool.serial_state == 'connected' else None),
                'shell_init': tool.shell_init,
                'term_rows': tool.term_rows,
                'term_cols': tool.term_cols,
                'prompt': tool.device_prompt,
                'cwd': tool.device_cwd,
                'uptime': round(time.time() - started_at, 1),
                'socket': SOCKET_PATH,
                'log': _server_log_path(),
                'updated': time.time(),
            }

    def write_status():
        snap = status_snapshot()
        path = _server_status_path()
        try:
            tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(snap, f, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
        except Exception:
            pass

    # Bind the socket BEFORE touching the serial port: clients can connect
    # immediately and see "reconnecting" instead of waiting for a COM open.
    if os.path.exists(SOCKET_PATH):
        try:
            os.unlink(SOCKET_PATH)
        except OSError:
            pass
    os.makedirs(os.path.dirname(SOCKET_PATH), exist_ok=True)
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        srv.bind(SOCKET_PATH)
        srv.listen(16)
    except Exception as e:
        log(f"❌ cannot bind {SOCKET_PATH}: {e}")
        tool.last_error = f'无法绑定 socket: {e}'
        write_status()
        return 1

    log(f"server ready: socket={SOCKET_PATH} serial={tool.port} @ {tool.baudrate}")
    write_status()

    def supervisor():
        """Keep the serial session healthy: probe every PING_INTERVAL and
        reopen the port with exponential backoff when it goes away."""
        backoff = 1.0
        while not stop_event.is_set():
            try:
                if tool.serial_state == 'connected' and tool._session_alive():
                    with serial_lock:
                        ok = tool.session_ping(timeout=5)
                    if ok:
                        backoff = 1.0
                        stop_event.wait(PING_INTERVAL)
                        continue
                    log(f"serial probe failed: {tool.last_error}")
                    write_status()
                # not connected -> one reconnect attempt at a time
                with serial_lock:
                    if stop_event.is_set():
                        break
                    if tool.serial_state == 'connected' and tool._session_alive():
                        continue
                    attempt = tool.reconnect_attempts + 1
                    initial = not tool._ever_connected
                    if attempt == 1 or attempt % 10 == 1:
                        log(f"{'connecting' if initial else 'reconnecting'} "
                            f"{tool.port} (attempt {attempt})...")
                    ok = tool.reconnect_once()
                if ok:
                    log(f"✅ serial "
                        f"{'connected' if initial else 'reconnected'}: "
                        f"{tool.port} @ {tool.baudrate}")
                    backoff = 1.0
                    write_status()
                    stop_event.wait(2)
                else:
                    if attempt == 1 or attempt % 10 == 0:
                        log(f"⚠️ reconnect failed (attempt {attempt}): "
                            f"{tool.last_error}")
                    write_status()
                    stop_event.wait(backoff)
                    backoff = min(backoff * 2, 5.0)
            except Exception as e:
                log(f"supervisor error: {e}")
                stop_event.wait(2)

    threading.Thread(target=supervisor, daemon=True).start()

    def disconnected_results(commands):
        reason = tool.last_error or '串口未连接'
        msg = (f"❌ 串口未连接（{tool.port}）: {reason}\n"
               "   服务器正在后台自动重连；稍后重试，或输入 reconnect 查看/触发重连")
        return [{'command': c, 'ok': False, 'output': msg,
                 'error': 'disconnected'} for c in commands]

    def maybe_recover(results) -> bool:
        """If the batch hit a lost serial port, wait for recovery briefly."""
        lost = any(r.get('error') in ('serial_closed', 'session_unresponsive')
                   for r in results)
        if not lost:
            return False
        with serial_lock:
            if tool.serial_state != 'connected' or not tool._session_alive():
                tool.reconnect(timeout=REQUEST_RECONNECT_WAIT, announce=False)
        write_status()
        return tool.serial_state == 'connected' and tool._session_alive()

    def send(conn, payload):
        conn.sendall((json.dumps(payload, ensure_ascii=False) + '\n')
                     .encode('utf-8'))

    def handle(conn):
        try:
            conn.settimeout(120)
            buf = b''
            while b'\n' not in buf:
                chunk = conn.recv(65536)
                if not chunk:
                    return
                buf += chunk
            req = json.loads(buf.split(b'\n')[0].decode('utf-8',
                                                        errors='replace'))
            commands = req.get('commands', [])
            if not isinstance(commands, list):
                commands = []
            status = status_snapshot()

            if commands == ['__WSLSERVER_STOP__']:
                stop_event.set()
                send(conn, {'results': [{'command': '__WSLSERVER_STOP__',
                                         'ok': True, 'output': 'stopping'}],
                            'status': status})
                conn.close()
                tool.stop_session()
                try:
                    os.unlink(SOCKET_PATH)
                except Exception:
                    pass
                tool.serial_state = 'disconnected'
                tool.last_error = 'server stopped'
                write_status()
                log("🛑 server stopped by request")
                os._exit(0)

            if commands == ['__WSLSERVER_STATUS__']:
                send(conn, {'results': [{'command': '__WSLSERVER_STATUS__',
                                         'ok': True, 'output': ''}],
                            'status': status})
                return

            if commands == ['__WSLSERVER_RESIZE__']:
                rows = req.get('rows')
                cols = req.get('cols')
                with serial_lock:
                    tool.set_terminal_size(rows, cols)
                write_status()
                send(conn, {'results': [{'command': '__WSLSERVER_RESIZE__',
                                         'ok': True, 'output': ''}],
                            'status': status_snapshot()})
                return

            if commands == ['__WSLSERVER_INTERRUPT__']:
                # deliberately does NOT take serial_lock: the command handler
                # is holding it while waiting for the device response
                log("interrupt requested")
                ok = tool.send_interrupt()
                send(conn, {'results': [{'command': '__WSLSERVER_INTERRUPT__',
                                         'ok': ok,
                                         'output': '已发送 Ctrl-C' if ok
                                                   else '会话不可用'}],
                            'status': status_snapshot()})
                return

            if commands == ['__WSLSERVER_RECONNECT__']:
                log("manual reconnect requested")
                with serial_lock:
                    tool.stop_session()
                    tool.serial_state = 'reconnecting'
                    tool.reconnect_attempts = 0
                    ok = tool.reconnect(timeout=10, announce=False)
                write_status()
                if ok:
                    out = f"✅ 串口已重新连接 ({tool.port} @ {tool.baudrate})"
                else:
                    out = f"❌ 重连失败: {tool.last_error}"
                send(conn, {'results': [{'command': '__WSLSERVER_RECONNECT__',
                                         'ok': ok, 'output': out}],
                            'status': status_snapshot()})
                return

            if req.get('stream'):
                cmd = commands[0] if commands else ''
                if (not cmd or tool.serial_state != 'connected' or
                        not tool._session_alive()):
                    send(conn, {'done': True, 'ok': False,
                                'error': '串口未连接',
                                'status': status_snapshot()})
                    return
                stop_flag = threading.Event()

                def on_chunk(data):
                    try:
                        conn.sendall((json.dumps(
                            {'chunk': base64.b64encode(
                                data.encode('utf-8')).decode('ascii')}) +
                            '\n').encode('utf-8'))
                    except Exception:
                        stop_flag.set()

                with serial_lock:
                    ok = tool.stream_command(cmd, on_chunk, stop_flag)
                try:
                    send(conn, {'done': True, 'ok': ok,
                                'status': status_snapshot()})
                except Exception:
                    pass
                return

            timeout = req.get('timeout', 60)
            try:
                timeout = float(timeout)
            except (TypeError, ValueError):
                timeout = 60.0
            timeout = max(1.0, min(timeout, 300.0))

            # one quick attempt if we happen to be disconnected; do not make
            # the client wait the full reconnect window just to be told "down"
            if tool.serial_state != 'connected' or not tool._session_alive():
                with serial_lock:
                    if (tool.serial_state != 'connected' or
                            not tool._session_alive()):
                        tool.reconnect_once()
                write_status()

            if tool.serial_state == 'connected' and tool._session_alive():
                with serial_lock:
                    results = tool.execute_batch(commands,
                                                 per_cmd_timeout=timeout,
                                                 fail_fast=False)
                if maybe_recover(results):
                    # retry only the commands that failed, never re-run
                    # commands that already succeeded (avoid side effects)
                    retry = [(i, c) for i, (c, r) in
                             enumerate(zip(commands, results))
                             if not r.get('ok')]
                    if retry:
                        with serial_lock:
                            retried = tool.execute_batch(
                                [c for _, c in retry],
                                per_cmd_timeout=timeout, fail_fast=False)
                        for (idx, _), new_result in zip(retry, retried):
                            results[idx] = new_result
            else:
                results = disconnected_results(commands)

            send(conn, {'results': results, 'status': status_snapshot()})
        except Exception as e:
            try:
                send(conn, {'results': [{'command': '', 'ok': False,
                                         'output': f'server error: {e}',
                                         'error': 'server_error'}],
                            'status': status_snapshot()})
            except Exception:
                pass
        finally:
            try:
                conn.close()
            except Exception:
                pass

    try:
        while not stop_event.is_set():
            try:
                conn, _ = srv.accept()
            except OSError:
                break
            threading.Thread(target=handle, args=(conn,), daemon=True).start()
    except KeyboardInterrupt:
        pass
    finally:
        stop_event.set()
        tool.stop_session()
        tool.serial_state = 'disconnected'
        tool.last_error = 'server stopped'
        try:
            os.unlink(SOCKET_PATH)
        except Exception:
            pass
        write_status()
        log("server stopped")
        if log_fp is not None:
            try:
                log_fp.close()
            except Exception:
                pass
    return 0


def main():
    """Main function"""
    parser = argparse.ArgumentParser(
        description="WSL Serial Debug Tool",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python3 wsl_serial.py -d                  # List available ports (--detect)
  python3 wsl_serial.py --connect           # Connect using config
  python3 wsl_serial.py -c "ls"             # Execute command (fast)
  python3 wsl_serial.py -i                  # Interactive mode (--interactive)
  python3 wsl_serial.py --server            # Start the serial server daemon
  python3 wsl_serial.py --server-status    # Check server status
  python3 wsl_serial.py --server-stop      # Stop the server

Shortcut (after install.sh, interactive mode):
  si                                      # = wsl-serial -i  (interactive)

Configuration:
  Config file location: ~/.wsl-serial/config.ini (auto-created)
  Edit config manually: vim ~/.wsl-serial/config.ini
        """
    )

    parser.add_argument('-d', '--detect', action='store_true', help='Detect available COM ports')
    parser.add_argument('--connect', action='store_true', help='Connect to device')
    parser.add_argument('-p', '--port', help='COM port (overrides config)')
    parser.add_argument('-b', '--baudrate', type=int, help='Baud rate (overrides config)')
    parser.add_argument('-c', '--command', action='append', help='Execute command (repeatable: -c cmd1 -c cmd2 runs them in one resident session)')
    parser.add_argument('--no-fail-fast', action='store_true', help='Batch mode: run all commands even if device stops responding')
    parser.add_argument('-f', '--batch-file', help='Batch mode: execute commands from file (one per line) in a single connection')
    parser.add_argument('--batch-json', action='store_true', help='With -f: output results as JSON')
    parser.add_argument('-q', '--quiet', action='store_true', help='Suppress banner/progress output (useful with --batch-json)')
    parser.add_argument('--json', action='store_true', help='Output results as JSON (AI-friendly format with exit code)')
    parser.add_argument('--force-release-port', metavar='PORT', help='Force release a COM port by killing processes holding it (Windows PowerShell)')
    parser.add_argument('--server', action='store_true', help='Run the serial server in the FOREGROUND (debugging)')
    parser.add_argument('--server-start', action='store_true', help='Start the serial server as a background daemon (returns once ready)')
    parser.add_argument('--no-server', action='store_true', help='Do not use/connect the server; run inline (legacy mode)')
    parser.add_argument('--no-shell-init', action='store_true',
                        help='Do not initialise the device shell (tty size, echo, aliases)')
    parser.add_argument('--simple-prompt', action='store_true',
                        help='Keep the plain "serial>" prompt')
    parser.add_argument('--no-color', action='store_true',
                        help='Disable ANSI colors in interactive mode')
    parser.add_argument('--server-status', action='store_true', help='Check whether the serial server is running')
    parser.add_argument('--server-health', action='store_true', help='Comprehensive health check: socket, response, port status')
    parser.add_argument('--server-stop', action='store_true', help='Stop the running serial server')
    parser.add_argument('-i', '--interactive', action='store_true', help='Interactive mode')
    parser.add_argument('--config', help='Custom config file path (default: ~/.wsl-serial/config.ini)')

    args = parser.parse_args()

    # the spawned server inherits this; an already-running server ignores it
    if args.no_shell_init:
        os.environ['WSL_SERIAL_SHELL_INIT'] = '0'

    # JSON mode implies quiet mode (suppress all banners)
    if args.json:
        args.quiet = True

    quiet = args.quiet

    def info(msg):
        if not quiet:
            print(msg)

    # Create tool instance
    tool = WSLSerial(args.config)
    tool.quiet = args.quiet
    if args.no_shell_init:
        tool.shell_init = False
    if args.simple_prompt:
        tool.prompt_style = 'simple'
    mode = (tool.color_mode or 'auto').lower()
    # NOTE: NO_COLOR is intentionally not honoured here. This tool is a
    # terminal emulator for a serial console and the DSH/agent environment
    # commonly exports NO_COLOR=1, which would silently remove all colors.
    # Use --no-color (or color=never) to disable them explicitly.
    if args.no_color or mode == 'never':
        tool.color_enabled = False
    elif mode == 'always':
        tool.color_enabled = True
    else:
        tool.color_enabled = sys.stdout.isatty()

    try:
        # ---- server lifecycle commands ----
        if args.server:
            return run_server()
        if getattr(args, 'server_start', False):
            # background daemon: detach and wait until the socket is ready
            if _socket_alive() and _server_status(timeout=2) is not None:
                st = _server_status(timeout=2)
                print(f"✅ server already running ({SOCKET_PATH})")
                if st:
                    print(f"   {st.get('port')} @ {st.get('baud')} — "
                          f"{_state_text(st.get('state'))}")
                return 0
            if _socket_alive():
                print("⚠️ 服务器 socket 存在但无响应，正在重启...")
                ok = _restart_server()
            else:
                ok = _spawn_server()
            if ok:
                print("✅ server started (background)")
                st = _server_status()
                if st and st.get('state') != 'connected':
                    print(f"⏳ 串口{_state_text(st.get('state'))}"
                          f"（{st.get('port')}）："
                          f"{st.get('last_error') or '正在打开串口...'}")
                    print("   服务器会在后台自动重连；"
                          "查看状态: wsl-serial --server-status")
            else:
                print(f"❌ server failed to start within "
                      f"{SERVER_START_TIMEOUT:.0f}s")
            return 0 if ok else 1
        if args.server_status:
            alive = _socket_alive()
            if not alive:
                print(f"serial server: 🔴 not running  (socket: {SOCKET_PATH})")
                return 1
            st = _server_status(timeout=3)
            if st is None:
                print(f"serial server: 🟡 socket alive but not responding "
                      f"({SOCKET_PATH})")
                print(f"   原因: {_LAST_CLIENT_ERROR or 'unknown'}")
                return 1
            state = st.get('state')
            icon = '🟢' if state == 'connected' else '🟡'
            print(f"serial server: {icon} running (PID {st.get('pid')})")
            print(f"  socket: {SOCKET_PATH}")
            print(f"  serial: {st.get('port')} @ {st.get('baud')} — "
                  f"{_state_text(state)}")
            if st.get('last_error'):
                print(f"  last error: {st.get('last_error')}")
            if st.get('reconnect_attempts'):
                print(f"  reconnect attempts: {st.get('reconnect_attempts')}")
            print(f"  shell-init: {'on' if st.get('shell_init') else 'off'}, "
                  f"term: {st.get('term_cols')}x{st.get('term_rows')}")
            if st.get('prompt'):
                print(f"  prompt: {st.get('prompt')}")
            if st.get('reconnects_total'):
                last = st.get('last_reconnect_at')
                when = (time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(last))
                        if last else 'unknown')
                print(f"  auto-reconnected: {st.get('reconnects_total')} "
                      f"time(s), last: {when}")
            return 0
        if args.server_health:
            print("🏥 Serial Server Health Check")
            print("=" * 40)
            port = tool.config.get('DEFAULT', 'port')
            baudrate = tool.config.getint('DEFAULT', 'baudrate')

            socket_ok = _socket_alive()
            print(f"{'✅' if socket_ok else '❌'} Socket: "
                  f"{'alive' if socket_ok else 'not alive'}")
            if socket_ok:
                print(f"   Path: {SOCKET_PATH}")

            st = _server_status(timeout=3) if socket_ok else None
            serial_ok = False
            response_ok = False
            if socket_ok and st is None:
                print("❌ Server status: no response")
                print(f"   Error: {_LAST_CLIENT_ERROR or 'unknown'}")
            elif st:
                print(f"✅ Server: PID {st.get('pid')}, "
                      f"uptime {st.get('uptime')}s")
                print(f"🔌 Serial: {st.get('port')} @ {st.get('baud')}")
                print(f"   Shell init: {'on' if st.get('shell_init') else 'off'}"
                      f", term: {st.get('term_cols')}x{st.get('term_rows')}")
                if st.get('prompt'):
                    print(f"   Prompt: {st.get('prompt')}")
                state = st.get('state')
                if state == 'connected':
                    print(f"✅ Serial connection: connected"
                          f" ({st.get('connected_for')}s)")
                    if st.get('reconnects_total'):
                        print(f"   Auto-reconnected: "
                              f"{st.get('reconnects_total')} time(s)")
                    serial_ok = True
                else:
                    print(f"❌ Serial connection: {_state_text(state)}")
                    print(f"   Last error: {st.get('last_error') or 'unknown'}")
                    print(f"   Reconnect attempts: "
                          f"{st.get('reconnect_attempts')}")
                if serial_ok:
                    print("📡 Testing command round-trip (echo health-check)...")
                    test_result = _client_request(['echo health-check'],
                                                  timeout=10)
                    out = ((test_result[0].get('output') or '').strip()
                           if test_result else '')
                    if test_result and test_result[0].get('ok') and out:
                        print("✅ Server/device response: OK")
                        print(f"   Output: {out[:80]}")
                        response_ok = True
                    else:
                        print("❌ Server/device response: FAILED")
                        if not test_result:
                            print(f"   Error: "
                                  f"{_LAST_CLIENT_ERROR or 'no response'}")
                        elif not test_result[0].get('ok'):
                            print(f"   Error: {test_result[0].get('output')}")
                        else:
                            print("   Error: 串口已打开但设备无回显"
                                  "（设备 shell 未启动/已挂起）")
            else:
                # server down: is the port free (i.e. can a new server start)?
                status = tool.test_connection(port, baudrate)
                if status == 'SUCCESS':
                    print(f"✅ Port {port}: available (server not running)")
                else:
                    print(f"❌ Port {port}: {tool._human_error(status)}")

            print(f"🔍 Server processes: "
                  f"{', '.join(map(str, _find_server_pids())) or 'none'}")
            print(f"📄 Log: {_server_log_path()}")

            overall_ok = bool(socket_ok and st and serial_ok and response_ok)
            print("=" * 40)
            print(f"Overall: {'✅ HEALTHY' if overall_ok else '❌ UNHEALTHY'}")
            if not overall_ok:
                print("\n💡 Troubleshooting:")
                if not socket_ok:
                    print("   - Server not running: wsl-serial --server-start")
                elif st is None:
                    print("   - Server unresponsive: wsl-serial --server-stop "
                          "&& wsl-serial --server-start")
                    print(f"   - See log: {_server_log_path()}")
                elif not serial_ok:
                    print("   - 服务器仍在运行并自动重连；检查设备是否接入、"
                          "端口号是否正确: wsl-serial -d")
                    print("   - 手动触发重连: 在交互模式输入 reconnect")
                    print("   - 串口被占用时可运行: wsl-serial "
                          f"--force-release-port {st.get('port')}")
                elif not response_ok:
                    print("   - 串口已打开但设备 shell 无响应：板子可能未启动/已挂起")
                    print("   - 重启板子后输入 reconnect")
            return 0 if overall_ok else 1
        if args.force_release_port:
            port = args.force_release_port or args.port or tool.config.get('DEFAULT', 'port')
            print(f"🔓 Attempting to force release port {port}...")
            result = force_release_port(port)
            if args.json:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            else:
                if result['success']:
                    print(f"✅ Successfully released port {port}")
                    if result['killed_processes']:
                        print(f"   Killed processes: {len(result['killed_processes'])}")
                        for proc in result['killed_processes']:
                            print(f"   - PID {proc['pid']}: {proc['name']}")
                else:
                    print(f"❌ Failed to release port: {result['error']}")
            return 0 if result['success'] else 1
        if args.server_stop:
            # graceful stop via the socket protocol first
            if _socket_alive():
                _client_request(['__WSLSERVER_STOP__'], timeout=5)
                for _ in range(30):
                    if not _socket_alive():
                        break
                    time.sleep(0.1)
            # fall back to stopping our server processes (never clients)
            pids = _stop_server_processes()
            try:
                if os.path.exists(SOCKET_PATH):
                    os.unlink(SOCKET_PATH)
            except OSError:
                pass
            still = _find_server_pids()
            if still:
                print(f"❌ server still running (PID "
                      f"{', '.join(map(str, still))})")
                return 1
            print("✅ server stopped")
            return 0

        info("🚀 WSL Serial Debug Tool v2.0")
        info("=" * 35)

        # Detect ports
        if args.detect:
            ports = tool.detect_ports()
            if ports:
                print("\n📱 Available COM Ports:")
                for i, port in enumerate(ports, 1):
                    print(f"  {i}. {port['port']} - {port['description']}")
                print(f"\n💡 Usage: python3 wsl_serial.py -p {ports[0]['port']} --connect")
            return 0

        # Connect for other operations
        server_mode = False
        if args.command or args.interactive or args.connect or args.batch_file:
            # Auto server mode: only skip if explicitly disabled or custom
            # port/baudrate were given on the command line.
            use_server = (not args.no_server and not args.port and
                          not args.baudrate)
            if use_server:
                if _socket_alive():
                    st = _server_status(timeout=2)
                    if st is None:
                        print("⚠️ 服务器 socket 存在但无响应，正在重启服务器...")
                        if not _restart_server():
                            print("❌ 服务器重启失败，回退到本地模式")
                            use_server = False
                    else:
                        info(f"📡 Using existing server (socket: {SOCKET_PATH})")
                        if args.no_shell_init:
                            print("⚠️ 已有服务器在运行；--no-shell-init 需要先 "
                                  "wsl-serial --server-stop 再启动才生效")
                else:
                    info("🚀 Starting serial server...")
                    if not _spawn_server():
                        print("❌ 服务器启动失败，回退到本地模式")
                        use_server = False
                    else:
                        info("✅ Server started successfully")

                if use_server:
                    info("📡 Server mode active")
                    st = _server_status(timeout=3)
                    if st:
                        if st.get('state') == 'connected':
                            info(f"🔌 {st.get('port')} @ {st.get('baud')} "
                                 "connected")
                        else:
                            print(f"⏳ {st.get('port')} @ {st.get('baud')} "
                                  f"{_state_text(st.get('state'))}: "
                                  f"{st.get('last_error') or '正在打开串口'}")
                            print("   🔄 服务器会在后台自动重连；"
                                  "交互模式输入 status 查看详情")
            if use_server:
                pass  # client path: no local connect needed
            elif not tool.connect(args.port, args.baudrate):
                return 1
            server_mode = use_server

        # Batch mode
        if args.batch_file:
            try:
                with open(args.batch_file, 'r', encoding='utf-8') as f:
                    commands = [ln.strip() for ln in f
                                if ln.strip() and not ln.strip().startswith('#')]
            except OSError as e:
                print(f"❌ Cannot read batch file: {e}")
                return 1
            if not commands:
                print("❌ Batch file is empty")
                return 1
            if server_mode:
                results = _client_request(commands, timeout=30)
                if results is None:
                    print(f"❌ server request failed: "
                          f"{_LAST_CLIENT_ERROR or 'unknown'}")
                    return 1
                ok_all = all(r['ok'] for r in results)
                if not ok_all and not args.no_fail_fast:
                    info("⚠️ some commands failed (fail-fast: server ran all)")
            else:
                info(f"📤 Batch: {len(commands)} command(s), single connection")
                results = tool.execute_batch(commands,
                                             fail_fast=not args.no_fail_fast)
                ok_all = all(r['ok'] for r in results)
            if args.batch_json:
                print(json.dumps(results, ensure_ascii=False, indent=2))
            else:
                for r in results:
                    status = '✅' if r['ok'] else '❌'
                    print(f"\n{status} $ {r['command']}")
                    print(r['output'])
            return 0 if ok_all else 1

        # Execute command(s)
        if args.command:
            if server_mode:
                results = _client_request(args.command, timeout=30)
                if results is None:
                    err = _LAST_CLIENT_ERROR or 'server request failed'
                    if args.json:
                        print(json.dumps({'success': False, 'exit_code': 1,
                                          'error': err},
                                         ensure_ascii=False, indent=2))
                    else:
                        print(f"❌ {err}")
                    return 1
                if args.json:
                    # AI-friendly JSON output with exit code
                    output = {
                        'success': all(r['ok'] for r in results),
                        'exit_code': 0 if all(r['ok'] for r in results) else 1,
                        'results': results
                    }
                    print(json.dumps(output, ensure_ascii=False, indent=2))
                else:
                    for r in results:
                        status = '✅' if r['ok'] else '❌'
                        if not args.quiet:
                            print(f"\n{status} $ {r['command']}")
                        print(r['output'])
                return 0 if all(r['ok'] for r in results) else 1
            if len(args.command) == 1:
                info(f"📤 Executing: {args.command[0]}")
                result = tool.execute_command(args.command[0])
                if args.json:
                    # AI-friendly JSON output
                    error = None
                    ok = True
                    if result is None or str(result).startswith('Error'):
                        ok = False
                        error = result
                    output = {
                        'success': ok,
                        'exit_code': 0 if ok else 1,
                        'command': args.command[0],
                        'output': result if ok else None,
                        'error': error
                    }
                    print(json.dumps(output, ensure_ascii=False, indent=2))
                    return 0 if ok else 1
                else:
                    info("📥 Result:")
                    print(result)
                    return 0 if result and not str(result).startswith('Error') else 1
            else:
                info(f"📤 Batch: {len(args.command)} command(s), resident session")
                results = tool.execute_batch(args.command,
                                              fail_fast=not args.no_fail_fast)
                if args.json:
                    output = {
                        'success': all(r['ok'] for r in results),
                        'exit_code': 0 if all(r['ok'] for r in results) else 1,
                        'results': results
                    }
                    print(json.dumps(output, ensure_ascii=False, indent=2))
                else:
                    for r in results:
                        status = '✅' if r['ok'] else '❌'
                        if not args.quiet:
                            print(f"\n{status} $ {r['command']}")
                        print(r['output'])
                if not all(r['ok'] for r in results):
                    return 1

        # Interactive mode
        elif args.interactive:
            tool.interactive_mode(server_mode=server_mode)

        # Just connect and show status
        elif args.connect:
            if server_mode:
                print("⏳ 等待串口连接（最多 15 秒）...")
                st = _wait_connected(timeout=15) or _server_status(timeout=3)
                if st and st.get('state') == 'connected':
                    print(f"🎉 串口已连接: {st.get('port')} @ {st.get('baud')}")
                    return 0
                if st:
                    print(f"❌ 串口未连接: "
                          f"{st.get('last_error') or st.get('state')}")
                    print("   服务器仍在后台自动重连；稍后用 "
                          "'wsl-serial --server-status' 查看")
                else:
                    print(f"❌ 无法获取服务器状态: "
                          f"{_LAST_CLIENT_ERROR or 'unknown'}")
                return 1
            print("🎉 Connection successful!")

        # Default: show help
        else:
            parser.print_help()

    except KeyboardInterrupt:
        print("\n\n👋 Interrupted by user")

    finally:
        tool.cleanup()

    return 0


if __name__ == "__main__":
    sys.exit(main())