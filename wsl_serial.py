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
import configparser
import argparse
from typing import List, Dict, Optional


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
                'timeout': '10'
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
                ['/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe', '-Command', ps_cmd],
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
                ['/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe', '-Command', ps_script],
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

    def connect(self, port: str = None, baudrate: int = None) -> bool:
        """Connect to device. On failure, explains WHY (port busy vs port
        config wrong) and offers interactive port re-selection."""
        port = port or self.config.get('DEFAULT', 'port')
        baudrate = baudrate or self.config.getint('DEFAULT', 'baudrate')

        if not self.quiet: print(f"🔌 Connecting to {port} @ {baudrate}...")

        status = self.test_connection(port, baudrate)
        if status == 'SUCCESS':
            self.port = port
            self.baudrate = baudrate
            self.is_connected = True
            if not self.quiet: print("✅ Connected successfully")
            # start resident session (on failure warns and falls back to one-shot)
            self.start_session()
            return True

        # explain the failure mode
        if status == 'PORT_BUSY':
            print(f"❌ {port} 被占用 —— 可能有残留进程持有串口（wsl-serial/python/putty）。")
            print("   排查: powershell.exe \"Get-Process | ? {$_.Name -match 'python|powershell'}\"")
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
            ['/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe',
             '-Command', ps_script],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
            encoding='utf-8',
            errors='replace',
            timeout=timeout
        )

    # ---- Resident session (long-lived PowerShell holding the port open) ----

    RESIDENT_PS = r'''
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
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
# wake the shell: send newlines until a real prompt comes back (the device
# shell can stall for a few seconds after the port is reopened)
$woke = $false
try {
    for ($i = 0; $i -lt 10; $i++) {
        $port.WriteLine("")
        Start-Sleep -Milliseconds 300
        if ($port.BytesToRead -gt 0) {
            $peek = $port.ReadExisting()
            if ($peek -match "[#$]") { $woke = $true; break }
        }
    }
    $port.DiscardInBuffer()
} catch {}
[Console]::Out.WriteLine($(if ($woke) { "E READY" } else { "E NOWAKE" }))
[Console]::Out.Flush()
while ($true) {
    $line = [Console]::In.ReadLine()
    if ($null -eq $line) { break }
    if ($line -eq "QUIT") { break }
    $parts = $line.Split("`t")
    if ($parts.Count -lt 2) { continue }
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
        $port.DiscardInBuffer()
        $port.WriteLine($cmd)
        $port.WriteLine("echo " + $marker)
        while ($attempts -lt 45) {
            if ($port.BytesToRead -gt 0) {
                $response += $port.ReadExisting()
                $hasData = $true
                $emptyReads = 0
                # break only when the marker appears at the START of a line
                # (= the marker OUTPUT line). The echoed command
                # 'echo __WSLRES_N__' also contains the marker, and breaking
                # on that echo truncates the response before the real output
                # arrives (root cause of intermittent empty responses).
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
        $response = $response + "`n[SERIAL_ERROR] " + $_.Exception.Message
    }
    $b64 = [Convert]::ToBase64String([System.Text.Encoding]::UTF8.GetBytes($response))
    [Console]::Out.WriteLine("R " + $b64)
    [Console]::Out.Flush()
}
try { $port.Close() } catch {}
'''

    def start_session(self) -> bool:
        """Start the resident PowerShell session holding the port open."""
        script = self.RESIDENT_PS.replace('%PORT%', str(self.port)).replace(
            '%BAUD%', str(self.baudrate))
        try:
            proc = subprocess.Popen(
                ['/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe',
                 '-NoProfile', '-NonInteractive', '-Command', script],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                universal_newlines=True, encoding='utf-8', errors='replace',
                bufsize=1)
        except Exception as e:
            if not self.quiet: print(f"⚠️ Resident session start failed: {e} (fallback to one-shot)")
            return False
        # wait for READY banner
        import threading, queue as _q
        q = _q.Queue()
        threading.Thread(target=lambda: [q.put(l) for l in proc.stdout],
                         daemon=True).start()
        try:
            banner = q.get(timeout=30)  # PS cold start can exceed 8s on loaded hosts
        except Exception:
            proc.kill()
            if not self.quiet: print("⚠️ Resident session no banner (fallback to one-shot)")
            return False
        if banner.startswith('E OPEN_FAIL'):
            proc.kill()
            print(f"⚠️ Resident session refused: {banner.strip()} (fallback to one-shot)")
            return False
        # E READY (shell awake) or E NOWAKE (shell didn't answer wake pings;
        # session still usable, empty-retry will cover the first commands)
        self._proc = proc
        self._q = q
        self._cmd_seq = 0
        if not self.quiet: print("⚡ Resident session active (port held open)")
        return True

    def _session_alive(self) -> bool:
        return getattr(self, '_proc', None) is not None and self._proc.poll() is None

    def _session_execute(self, command: str, timeout: float = 10.0):
        """Send one command over the resident session. Returns (raw_response,
        marker) or None if the session is dead/unusable (caller may fall back)."""
        if not self._session_alive() or self._q is None or self._proc is None:
            return None
        self._cmd_seq += 1
        marker = f"__WSLRES_{self._cmd_seq}__"
        payload = base64.b64encode(command.encode('utf-8')).decode('ascii')
        try:
            self._proc.stdin.write(f"{marker}\t{payload}\n")
            self._proc.stdin.flush()
            line = self._q.get(timeout=timeout)
        except Exception:
            return None
        if line.startswith('R '):
            try:
                resp = base64.b64decode(line[2:]).decode('utf-8', errors='replace')
                if resp.strip() == '':
                    # drain any stale lines from previous commands before
                    # retrying, so a late response can't be misattributed
                    stale = []
                    try:
                        while True:
                            stale.append(self._q.get_nowait())
                    except Exception:
                        pass
                    if stale and not self.quiet:
                        print(f"⚠️ drained {len(stale)} stale line(s)")
                    time.sleep(0.3)
                    self._cmd_seq += 1
                    marker = f"__WSLRES_{self._cmd_seq}__"
                    self._proc.stdin.write(f"{marker}\t{payload}\n")
                    self._proc.stdin.flush()
                    line2 = self._q.get(timeout=timeout)
                    if line2.startswith('R '):
                        resp = base64.b64decode(line2[2:]).decode('utf-8',
                                                                   errors='replace')
                return (resp, marker)
            except Exception as e:
                return (f"[session error] bad response: {e}", marker)
        if line.startswith('E '):
            return (f"[session error] {line.strip()}", marker)
        return None

    def stop_session(self):
        """Shut down the resident session cleanly."""
        proc = getattr(self, '_proc', None)
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.stdin.write("QUIT\n")
                proc.stdin.flush()
                try:
                    proc.wait(timeout=3)
                except Exception:
                    proc.kill()
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        self._proc = None
        self._q = None

    def execute_command(self, command: str) -> str:
        """Execute a single command; prefers the resident session, falls back
        to a one-shot PowerShell run."""
        if not self.is_connected:
            return "Error: Not connected"

        if self._session_alive():
            r = self._session_execute(command)
            if r is not None:
                resp, marker = r
                return self._clean_response(resp, command, marker)
            # session died mid-command: restart and retry once on the new
            # session; if that also fails, fall through to one-shot
            if not self.quiet: print("⚠️ Resident session died, restarting...")
            self.stop_session()
            if not self.start_session():
                pass  # fall through to one-shot
            else:
                r = self._session_execute(command)
                if r is not None:
                    resp, marker = r
                    return self._clean_response(resp, command, marker)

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
                m = re.search(r'__CMD_BEGIN__\r?\n(.*?)\r?\n?__CMD_END__', out, re.S)
                if m:
                    return self._clean_response(m.group(1), command, marker)
                return out.strip()
            else:
                return f"Error: {result.stderr}"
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

    def execute_batch(self, commands: List[str], per_cmd_timeout: int = 6,
                      fail_fast: bool = True) -> List[Dict]:
        """Execute many commands. Prefers the resident session (one open port,
        no per-command PowerShell startup); fails fast after 2 consecutive
        empty responses (device likely hung)."""
        if not self.is_connected:
            return [{'command': '', 'output': 'Error: Not connected', 'ok': False}]

        outputs = []
        consecutive_empty = 0
        aborted = False
        for command in commands:
            if aborted:
                outputs.append({'command': command,
                                'output': 'Error: skipped (fail-fast aborted)',
                                'ok': False})
                continue
            r = self._session_execute(command, timeout=per_cmd_timeout)
            if r is None:
                # try one session restart, then give up on remaining
                if not self.quiet: print("⚠️ Session unusable, attempting restart...")
                self.stop_session()
                if self.start_session():
                    r = self._session_execute(command, timeout=per_cmd_timeout)
            if r is None or r[0].strip() == '':
                consecutive_empty += 1
                outputs.append({'command': command,
                                'output': 'Error: no response (empty)',
                                'ok': False})
                if fail_fast and consecutive_empty >= 2:
                    if not self.quiet: print("❌ 2 consecutive empty responses, aborting batch "
                                    "(device likely hung)")
                    aborted = True
            else:
                consecutive_empty = 0
                outputs.append({'command': command,
                                'output': self._clean_response(r[0], command, r[1]),
                                'ok': True})
        return outputs
    
    _BUILTIN_CMDS = ['help', 'uboot', 'reconnect', 'quit', 'exit', 'q',
                     'ls ', 'ps -A', 'pwd', 'date', 'uptime', 'df -h',
                     'free', 'dmesg ', 'logcat ', 'getprop ', 'cat ',
                     'cd ', 'echo ', 'head ', 'tail ', 'grep ', 'mount']

    def _complete(self, text, state):
        """readline completer: builtin commands + device-side path completion.
        Device path queries are cached per line: first Tab issues the serial
        query (may take ~0.5s), subsequent Tabs reuse the cached result."""
        line = readline.get_line_buffer()
        results = []
        if state == 0:
            m = re.match(r'^\s*(cd|cat|ls|head|tail|grep|more|md5sum|chmod|rm|cp|mv)\s+(.*)$', line)
            if m and m.group(2):
                frag = m.group(2)
                if self._completion_cache_key != line:
                    self._completion_cache_key = line
                    self._completion_cache = []
                    try:
                        glob_cmd = f'ls -1dp {frag}* 2>/dev/null | head -20'
                        out = self.execute_command(glob_cmd)
                        if out and not out.startswith('Error'):
                            cands = [l.strip() for l in out.split('\n') if l.strip()]
                            self._completion_cache = [
                                c for c in cands
                                if c.startswith(frag.rsplit('/', 1)[0] or '/')]
                    except Exception:
                        self._completion_cache = []
                results = self._completion_cache
            if not results:
                results = [c for c in self._BUILTIN_CMDS
                           if c.startswith(text)] if text else list(self._BUILTIN_CMDS)
        try:
            return results[state]
        except IndexError:
            return None

    def interactive_mode(self):
        """Optimized interactive command mode with Tab completion"""
        if not self.is_connected:
            print("❌ Not connected to device")
            return

        if READLINE:
            readline.set_completer(self._complete)
            # complete on everything including '/' and '-' (path chars)
            readline.set_completer_delims(' \t\n')
            readline.parse_and_bind('tab: complete')
            print("⌨️  Tab completion enabled (commands + device paths)")
        else:
            print("⚠️ readline not available, completion disabled")

        print(f"🎮 Interactive mode on {self.port} @ {self.baudrate}")
        print("Type 'quit' to exit, 'help' for commands, 'uboot' for U-Boot commands")
        print("⚡ Optimized for fast response (ls, ps, etc.)")
        print("-" * 55)
        
        consecutive_empty = 0
        while True:
            try:
                user_input = input(f"{self.port}> ").strip()

                if user_input.lower() in ['quit', 'exit', 'q']:
                    break
                elif user_input.lower() == 'help':
                    self._show_help()
                elif user_input.lower() == 'uboot':
                    self._show_uboot_help()
                elif user_input.lower() == 'reconnect':
                    print("🔄 restarting resident session...")
                    self.stop_session()
                    self.is_connected = True
                    if self.start_session():
                        print("✅ resident session active")
                        consecutive_empty = 0
                    else:
                        print("⚠️ session start failed (one-shot fallback)")
                elif user_input:
                    result = self.execute_command(user_input)
                    # empty output is legitimate (e.g. 'cd' prints nothing):
                    # only warn on real failures, not on empty-but-successful
                    if result is None or str(result).startswith('Error'):
                        consecutive_empty += 1
                        print("⚠️ (无响应 — 设备 shell 未应答;重启板子或输入 reconnect)")
                        if consecutive_empty >= 3 and not self._session_alive():
                            print("🔄 session dead, restarting...")
                            self.stop_session()
                            self.start_session()
                            consecutive_empty = 0
                    else:
                        consecutive_empty = 0
                        if str(result).strip():
                            print(result)
                        else:
                            print("(ok, no output)")
                    
            except KeyboardInterrupt:
                print("\n👋 Goodbye!")
                break
    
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

SOCKET_PATH = os.path.expanduser("~/.wsl-serial/wsl-serial.sock")
SERVER_START_TIMEOUT = 45.0  # PS cold start on a loaded host can take 10s+ each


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


def _client_request(commands, timeout=60.0):
    """Send commands to the server. Returns list of {command, output, ok}
    dicts, or None if server unreachable."""
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(timeout)
        s.connect(SOCKET_PATH)
        req = json.dumps({'commands': commands}) + '\n'
        s.sendall(req.encode('utf-8'))
        buf = b''
        while b'\n' not in buf:
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
        s.close()
        line = buf.split(b'\n')[0].decode('utf-8', errors='replace')
        return json.loads(line).get('results')
    except Exception:
        return None


def _spawn_server():
    """Start the server as a detached background process."""
    try:
        subprocess.Popen(
            [sys.executable, os.path.abspath(__file__), '--server'],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True)
    except Exception:
        pass
    t0 = time.time()
    while time.time() - t0 < SERVER_START_TIMEOUT:
        if _socket_alive():
            return True
        time.sleep(0.3)
    return False


def run_server():
    """Server main loop: hold the serial session, serve client requests."""
    tool = WSLSerial()
    tool.quiet = True
    serial_lock = threading.Lock()  # one request at a time: the resident
    # session is a single stdin/stdout pipe, concurrent writers interleave
    print(f"🖥️  wsl-serial server starting, socket={SOCKET_PATH}", flush=True)
    if not tool.connect():
        print("❌ server: cannot connect to serial device", flush=True)
        return 1
    if not tool._session_alive():
        print("❌ server: resident session did not start", flush=True)
        return 1

    # stale socket cleanup then bind
    if os.path.exists(SOCKET_PATH):
        os.unlink(SOCKET_PATH)
    os.makedirs(os.path.dirname(SOCKET_PATH), exist_ok=True)
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(SOCKET_PATH)
    srv.listen(8)
    print(f"✅ server ready on {SOCKET_PATH} "
          f"({tool.port} @ {tool.baudrate})", flush=True)

    # serial-health watchdog: probe every 60s; restart session if dead
    def watchdog():
        while True:
            time.sleep(60)
            if not tool._session_alive():
                print("🔁 server: session dead, restarting...", flush=True)
                tool.stop_session()
                tool.start_session()
    threading.Thread(target=watchdog, daemon=True).start()

    try:
        while True:
            conn, _ = srv.accept()
            def handle(conn=conn):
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
                    if commands == ['__WSLSERVER_STOP__']:
                        conn.sendall((json.dumps({'results': [
                            {'command': '__WSLSERVER_STOP__', 'ok': True,
                             'output': 'stopping'}]}) + '\n').encode('utf-8'))
                        conn.close()
                        # deterministic shutdown: clean up serial + socket,
                        # then hard-exit (SIGINT from a worker thread is not
                        # reliably delivered to the accept() loop)
                        try:
                            tool.stop_session()
                        except Exception:
                            pass
                        try:
                            os.unlink(SOCKET_PATH)
                        except Exception:
                            pass
                        print("🛑 server stopped by request", flush=True)
                        os._exit(0)
                    timeout = req.get('timeout', 60)
                    with serial_lock:
                        results = tool.execute_batch(commands,
                                                     per_cmd_timeout=timeout,
                                                     fail_fast=False)
                    conn.sendall((json.dumps({'results': results}) + '\n')
                                 .encode('utf-8'))
                except Exception as e:
                    try:
                        conn.sendall((json.dumps(
                            {'results': [{'command': '', 'ok': False,
                                          'output': f'server error: {e}'}]})
                            + '\n').encode('utf-8'))
                    except Exception:
                        pass
                finally:
                    try:
                        conn.close()
                    except Exception:
                        pass
            threading.Thread(target=handle, daemon=True).start()
    except KeyboardInterrupt:
        pass
    finally:
        tool.stop_session()
        try:
            os.unlink(SOCKET_PATH)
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
    parser.add_argument('--server', action='store_true', help='Run the serial server in the FOREGROUND (debugging)')
    parser.add_argument('--server-start', action='store_true', help='Start the serial server as a background daemon (returns once ready)')
    parser.add_argument('--no-server', action='store_true', help='Do not use/connect the server; run inline (legacy mode)')
    parser.add_argument('--server-status', action='store_true', help='Check whether the serial server is running')
    parser.add_argument('--server-stop', action='store_true', help='Stop the running serial server')
    parser.add_argument('-i', '--interactive', action='store_true', help='Interactive mode')
    parser.add_argument('--config', help='Custom config file path (default: ~/.wsl-serial/config.ini)')
    
    args = parser.parse_args()

    quiet = args.quiet

    def info(msg):
        if not quiet:
            print(msg)

    # Create tool instance
    tool = WSLSerial(args.config)
    tool.quiet = args.quiet

    try:
        # ---- server lifecycle commands ----
        if args.server:
            return run_server()
        if getattr(args, 'server_start', False):
            # background daemon: detach and wait until socket is ready
            if _socket_alive():
                print("✅ server already running "
                      f"({SOCKET_PATH})")
                return 0
            ok = _spawn_server()
            print("✅ server started (background)"
                  if ok else
                  "❌ server failed to start within "
                  f"{SERVER_START_TIMEOUT}s (device connected?)")
            return 0 if ok else 1
        if args.server_status:
            alive = _socket_alive()
            print(f"serial server: {'🟢 running' if alive else '🔴 not running'}"
                  f"  (socket: {SOCKET_PATH})")
            return 0 if alive else 1
        if args.server_stop:
            results = _client_request([ '__WSLSERVER_STOP__' ], timeout=5) \
                if _socket_alive() else None
            # graceful stop via special command; server treats it as quit
            if results is None:
                # brute force: find and kill server processes
                subprocess.run(['pkill', '-f', 'wsl_serial.py --server'],
                               capture_output=True)
            import time as _t
            _t.sleep(1)
            print("server stopped" if not _socket_alive() else
                  "server still running (pkill failed?)")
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
            use_server = (not args.no_server and not args.interactive
                          and not args.port and not args.baudrate)
            if use_server:
                # client mode: server holds the port (auto-start if needed)
                if not _socket_alive() and not _spawn_server():
                    info("💡 server unavailable, falling back to inline mode")
                    use_server = False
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
                results = _client_request(
                    commands, timeout=20 + 10 * len(commands)) or []
                if not results:
                    print("❌ server request failed")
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
                results = _client_request(args.command, timeout=90) or []
                if not results:
                    print("❌ server request failed")
                    return 1
                for r in results:
                    status = '✅' if r['ok'] else '❌'
                    if not args.quiet:
                        print(f"\n{status} $ {r['command']}")
                    print(r['output'])
                return 0 if all(r['ok'] for r in results) else 1
            if len(args.command) == 1:
                info(f"📤 Executing: {args.command[0]}")
                result = tool.execute_command(args.command[0])
                info("📥 Result:")
                print(result)
            else:
                info(f"📤 Batch: {len(args.command)} command(s), resident session")
                results = tool.execute_batch(args.command,
                                              fail_fast=not args.no_fail_fast)
                for r in results:
                    status = '✅' if r['ok'] else '❌'
                    if not args.quiet:
                        print(f"\n{status} $ {r['command']}")
                    print(r['output'])
                if not all(r['ok'] for r in results):
                    return 1
        
        # Interactive mode
        elif args.interactive:
            tool.interactive_mode()
        
        # Just connect and show status
        elif args.connect:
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