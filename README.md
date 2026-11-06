# WSL Serial Debug Tool

A simple and fast serial communication tool for WSL (Windows Subsystem for Linux).

## Features

- 🔍 Auto port detection
- ⚡ Fast command execution (1-2 seconds)
- 🎮 Interactive mode
- 🔁 Long-lived connection with automatic reconnect (port unplug / board reboot / server crash)
- 🩺 Clear connect-failure reasons (port busy / missing / PowerShell timeout)
- 📱 Android debugging optimized
- ⚙️ Global configuration

## Requirements

### System Requirements
- **WSL 2** (Windows Subsystem for Linux)
- **Python 3.7+** (Required - Python 3.6 not supported)
- **PowerShell** (automatically configured during installation)

### Python Version Check

Check your Python version:
```bash
python3 --version
```

**If Python < 3.7:** You need to upgrade Python first (see below).

## Installation

### Standard Installation (Python 3.7+)

```bash
# Clone the repository
git clone https://github.com/YOUR_USERNAME/wsl-serial-tool.git
cd wsl-serial-tool

# Install globally
chmod +x install.sh && ./install.sh
```

The installation script will:
- ✅ Check WSL environment
- ✅ Verify Python version
- ✅ Configure PowerShell path automatically
- ✅ Install the tool globally
- ✅ Create convenient aliases

### Python Version Upgrade (Python 3.6 users)

If you have Python 3.6, run this script first:

```bash
sudo ./setup_python_env.sh
```

This script will:
- Install Python 3.8 alongside your existing Python 3.6
- Use Chinese mirrors (Aliyun) for faster download
- Not affect your current Python 3.6 environment
- Configure the tool to use Python 3.8

After upgrading, run the installation script:
```bash
./install.sh
```

## Quick Start

```bash
# Detect ports
wsl-serial -d

# Interactive mode
wsl-serial -i

# Execute command
wsl-serial -c "ps -A"
```

## Long-lived Sessions & Auto-Reconnect

The serial port is owned by a background server, so the port stays open between
commands and PowerShell does not restart for every command.

- The server probes the port every few seconds (without writing to the device).
- If the port closes (device unplugged, board re-enumerated/rebooted), the server
  logs the reason, reports it to clients, and reopens the port with backoff until
  the device comes back.
- If the server process itself dies, the next command starts a new one
  automatically (a stale socket is cleaned up).
- Commands issued while disconnected fail with an explicit message instead of
  returning `[SERIAL_ERROR] ...` as if it were command output.

Useful commands:

```bash
wsl-serial --server-status     # socket + serial state + last error + attempts
wsl-serial --server-health     # full health check (exit 0 = healthy)
wsl-serial --server-start      # start daemon (returns immediately)
wsl-serial --server-stop       # stop the daemon for this user
```

Inside interactive mode (`si` / `wsl-serial -i`):

```
status       # connection state, last error, reconnect attempts/count
reconnect    # force a reopen now (after a board reboot or USB re-plug)
quit         # exit
```

`status` also reports how many times the port has been reopened since the
server started and when it last happened, which makes recurring cable/board
problems easy to spot.

If a command is running when the port disappears, the client waits a few seconds
for an automatic reconnect and retries the failed command. If the device is still
gone, it prints a clear error and the server keeps retrying in the background.

### Tests

No hardware is needed for the stability tests (they use a fake PowerShell):

```bash
python3 -m unittest discover -s tests -v
```

## Configuration

Configuration file: `~/.wsl-serial/config.ini` (auto-created)

```ini
[DEFAULT]
port = COM58
baudrate = 1500000
timeout = 10
```

Edit if needed: `vim ~/.wsl-serial/config.ini`

## Android Examples

```bash
# Device info
wsl-serial -c "getprop ro.product.model"
wsl-serial -c "getprop ro.build.version.release"

# System status
wsl-serial -c "free -m"
wsl-serial -c "ps -A | head -10"

# Debug logs
wsl-serial -c "dmesg | tail -10"
wsl-serial -c "logcat -d | tail -10"
```

## Troubleshooting

### Python Version Errors

**Error: `__init__() got an unexpected keyword argument 'capture_output'`**

This means you're using Python 3.6, which is not supported. Solution:
```bash
sudo ./setup_python_env.sh
```

**Error: `__init__() got an unexpected keyword argument 'text'`**

Same issue - Python version too old. Run the upgrade script above.

### PowerShell Errors

**Error: `No such file or directory: 'powershell.exe'`**

The installation script should handle this automatically. If not:
1. Re-run the installation: `./install.sh`
2. Or manually add to `~/.bashrc`:
   ```bash
   export PATH="$PATH:/mnt/c/Windows/System32/WindowsPowerShell/v1.0"
   ```
3. Then: `source ~/.bashrc`

### Serial Port Issues

**No ports detected?**
- Check Device Manager (Win+R → `devmgmt.msc`)
- Ensure device is connected
- Verify the port appears in Device Manager

**Connection failed?**
- Verify COM port number: `wsl-serial -d`
- Check baud rate (1500000 for Android, 115200 for embedded systems)
- Close other programs using the serial port
- Inspect the reason: `wsl-serial --server-health` (shows the last serial error
  and reconnect attempts)
- See the server log: `~/.wsl-serial/server.log`
- The server keeps retrying in the background; run `wsl-serial -i` and type
  `status` / `reconnect`

**Permission denied?**
- Run as administrator in Windows
- Or check device permissions

## License

MIT License - see LICENSE file.

---

Simple, fast, reliable. Perfect for Android and embedded debugging.
