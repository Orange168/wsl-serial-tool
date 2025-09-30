# WSL Serial Debug Tool

A simple and fast serial communication tool for WSL (Windows Subsystem for Linux).

## Features

- 🔍 Auto port detection
- ⚡ Fast command execution (1-2 seconds)
- 🎮 Interactive mode
- 📱 Android debugging optimized
- ⚙️ Global configuration

## Requirements

- WSL 2 (Windows Subsystem for Linux)
- Python 3.6+
- PowerShell (Windows PATH)

## Installation

```bash
# Clone and install globally
git clone https://github.com/YOUR_USERNAME/wsl-serial-tool.git
cd wsl-serial-tool
chmod +x install.sh && ./install.sh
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

**No ports detected?**
- Check Device Manager (Win+R → `devmgmt.msc`)
- Ensure device is connected

**Connection failed?**
- Verify COM port number
- Check baud rate (1500000 for Android, 115200 for others)

## License

MIT License - see LICENSE file.

---

Simple, fast, reliable. Perfect for Android and embedded debugging.
