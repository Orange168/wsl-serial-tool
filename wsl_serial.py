#!/usr/bin/env python3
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
        
        # Performance optimization: cache common commands
        self.quick_commands = {
            'ls', 'ps', 'pwd', 'date', 'whoami', 'id', 'uptime', 
            'df', 'free', 'top', 'cat', 'echo', 'uname', 'mount'
        }
        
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
                ['powershell.exe', '-Command', ps_cmd],
                capture_output=True,
                text=True,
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
    
    def test_connection(self, port: str, baudrate: int) -> bool:
        """Fast connection test"""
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
    Write-Output "ERROR: $($_.Exception.Message)"
}}
            '''.strip()
            
            result = subprocess.run(
                ['powershell.exe', '-Command', ps_script],
                capture_output=True,
                text=True,
                encoding='utf-8',
                errors='replace',
                timeout=3  # Fast timeout
            )
            
            return 'SUCCESS' in result.stdout
            
        except Exception:
            return False
    
    def connect(self, port: str = None, baudrate: int = None) -> bool:
        """Connect to device"""
        port = port or self.config.get('DEFAULT', 'port')
        baudrate = baudrate or self.config.getint('DEFAULT', 'baudrate')
        
        print(f"🔌 Connecting to {port} @ {baudrate}...")
        
        if self.test_connection(port, baudrate):
            self.port = port
            self.baudrate = baudrate
            self.is_connected = True
            print("✅ Connected successfully")
            return True
        else:
            print("❌ Connection failed")
            return False
    
    def execute_command(self, command: str) -> str:
        """Optimized command execution"""
        if not self.is_connected:
            return "Error: Not connected"
        
        # Determine if this is a quick command
        cmd_word = command.split()[0].lower() if command else ""
        is_quick = (cmd_word in self.quick_commands or 
                   len(command) <= 15 or 
                   '|' not in command)
        
        # Optimize timeouts based on command type
        if is_quick:
            read_timeout = 2000    # 2 seconds
            initial_wait = 150     # 150ms
            max_attempts = 15      # 1.5 seconds max
            check_interval = 80    # 80ms intervals
        else:
            read_timeout = 5000    # 5 seconds
            initial_wait = 300     # 300ms
            max_attempts = 25      # 2.5 seconds max
            check_interval = 100   # 100ms intervals
        
        try:
            ps_script = f'''
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
try {{
    $port = New-Object System.IO.Ports.SerialPort "{self.port}", {self.baudrate}
    $port.ReadTimeout = {read_timeout}
    $port.WriteTimeout = 1500
    $port.Encoding = [System.Text.Encoding]::UTF8
    $port.Open()
    
    if ($port.IsOpen) {{
        $port.WriteLine("{command}")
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
                
                # Quick exit for simple commands with prompt
                if ($response -match "console:/.*\\$ $" -or 
                    ($response -match "[#$]\\s*$" -and $hasData)) {{
                    break
                }}
            }} else {{
                if ($hasData) {{
                    $emptyReads++
                    # If we have data and no new data for a while, likely done
                    if ($emptyReads -ge 3) {{
                        break
                    }}
                }}
            }}
            Start-Sleep -Milliseconds {check_interval}
            $attempts++
        }}
        
        $port.Close()
        [Console]::WriteLine($response)
    }}
}} catch {{
    Write-Output "ERROR: $($_.Exception.Message)"
}}
            '''.strip()
            
            timeout = 4 if is_quick else 8
            result = subprocess.run(
                ['powershell.exe', '-Command', ps_script],
                capture_output=True,
                text=True,
                encoding='utf-8',
                errors='replace',
                timeout=timeout
            )
            
            if result.returncode == 0:
                return result.stdout.strip()
            else:
                return f"Error: {result.stderr}"
                
        except subprocess.TimeoutExpired:
            return "Error: Command timeout"
        except Exception as e:
            return f"Error: {e}"
    
    def interactive_mode(self):
        """Optimized interactive command mode"""
        if not self.is_connected:
            print("❌ Not connected to device")
            return
        
        print(f"🎮 Interactive mode on {self.port} @ {self.baudrate}")
        print("Type 'quit' to exit, 'help' for commands, 'uboot' for U-Boot commands")
        print("⚡ Optimized for fast response (ls, ps, etc.)")
        print("-" * 55)
        
        while True:
            try:
                user_input = input(f"{self.port}> ").strip()
                
                if user_input.lower() in ['quit', 'exit', 'q']:
                    break
                elif user_input.lower() == 'help':
                    self._show_help()
                elif user_input.lower() == 'uboot':
                    self._show_uboot_help()
                elif user_input:
                    # Show quick mode indicator for simple commands
                    cmd_word = user_input.split()[0].lower()
                    if cmd_word in self.quick_commands:
                        print("⚡ Quick mode...")
                    
                    result = self.execute_command(user_input)
                    print(result)
                    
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
        try:
            shutil.rmtree(self.temp_dir)
        except:
            pass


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

Configuration:
  Config file location: ~/.wsl-serial/config.ini (auto-created)
  Edit config manually: vim ~/.wsl-serial/config.ini
        """
    )
    
    parser.add_argument('-d', '--detect', action='store_true', help='Detect available COM ports')
    parser.add_argument('--connect', action='store_true', help='Connect to device')
    parser.add_argument('-p', '--port', help='COM port (overrides config)')
    parser.add_argument('-b', '--baudrate', type=int, help='Baud rate (overrides config)')
    parser.add_argument('-c', '--command', help='Execute single command')
    parser.add_argument('-i', '--interactive', action='store_true', help='Interactive mode')
    parser.add_argument('--config', help='Custom config file path (default: ~/.wsl-serial/config.ini)')
    
    args = parser.parse_args()
    
    # Create tool instance
    tool = WSLSerial(args.config)
    
    try:
        print("🚀 WSL Serial Debug Tool v2.0")
        print("=" * 35)
        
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
        if args.command or args.interactive or args.connect:
            if not tool.connect(args.port, args.baudrate):
                return 1
        
        # Execute command
        if args.command:
            print(f"📤 Executing: {args.command}")
            result = tool.execute_command(args.command)
            print("📥 Result:")
            print(result)
        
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