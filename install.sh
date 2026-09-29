#!/bin/bash
# WSL Serial Debug Tool - Global Installation Script

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TOOL_NAME="wsl-serial"
INSTALL_DIR="/usr/local/bin"
SOURCE_FILE="$SCRIPT_DIR/wsl_serial.py"

echo "🚀 Installing WSL Serial Debug Tool globally..."
echo ""

# ==================== 环境检查 ====================
echo "🔍 Checking environment..."

# 1. 检查是否为 WSL 环境
if ! uname -r | grep -qi microsoft; then
    echo "❌ Error: This tool requires WSL (Windows Subsystem for Linux)"
    exit 1
fi
echo "✅ WSL environment detected"

# 2. 检查 Python 版本
PYTHON_VERSION=$(python3 -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')" 2>/dev/null || echo "0.0")
echo "   Python version: $PYTHON_VERSION"

if (( $(echo "$PYTHON_VERSION < 3.7" | bc -l 2>/dev/null || echo 1) )); then
    echo "⚠️  Warning: Python $PYTHON_VERSION detected (requires 3.7+)"
    echo "   Please run: sudo ./setup_python_env.sh"
    echo ""
    read -p "Continue anyway? (y/N): " -n 1 -r
    echo ""
    if [[ ! $REPLY =~ ^[Yy]$ ]]; then
        exit 1
    fi
fi

# 3. 检查 PowerShell 路径
echo ""
echo "🔍 Checking PowerShell availability..."
PS_FULL_PATH="/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"

if [ ! -f "$PS_FULL_PATH" ]; then
    echo "❌ Error: PowerShell not found at $PS_FULL_PATH"
    exit 1
fi

if command -v powershell.exe &> /dev/null; then
    echo "✅ PowerShell is available in PATH"
else
    echo "⚠️  PowerShell not in PATH, configuring..."
    
    # 添加 PowerShell 到 .bashrc
    BASHRC="$HOME/.bashrc"
    if ! grep -q "Windows PowerShell Path" "$BASHRC" 2>/dev/null; then
        cat >> "$BASHRC" << 'EOF'

# Windows PowerShell Path for WSL
export PATH="$PATH:/mnt/c/Windows/System32/WindowsPowerShell/v1.0"
EOF
        echo "✅ Added PowerShell to PATH in ~/.bashrc"
        echo "   (Will take effect in new terminal sessions)"
    fi
    
    # 修改工具使用完整路径（向后兼容）
    if [ -f "$SOURCE_FILE" ]; then
        # 备份
        if [ ! -f "$SOURCE_FILE.original" ]; then
            cp "$SOURCE_FILE" "$SOURCE_FILE.original"
        fi
        
        # 替换为完整路径
        sed -i "s|'powershell\.exe'|'$PS_FULL_PATH'|g" "$SOURCE_FILE"
        echo "✅ Configured tool to use PowerShell full path"
    fi
fi

echo ""
echo "==================== Installation ===================="

# Check if source file exists
if [[ ! -f "$SOURCE_FILE" ]]; then
    echo "❌ Error: wsl_serial.py not found in $SCRIPT_DIR"
    exit 1
fi

# Make the original script executable
chmod +x "$SOURCE_FILE"
echo "✅ Made wsl_serial.py executable"

# Check if we have sudo privileges
if [[ $EUID -ne 0 ]]; then
    echo "🔐 Creating symbolic link (requires sudo)..."
    sudo ln -sf "$SOURCE_FILE" "$INSTALL_DIR/$TOOL_NAME"
else
    echo "🔗 Creating symbolic link..."
    ln -sf "$SOURCE_FILE" "$INSTALL_DIR/$TOOL_NAME"
fi

echo "✅ Created symbolic link: $INSTALL_DIR/$TOOL_NAME -> $SOURCE_FILE"

# Verify installation
if command -v "$TOOL_NAME" >/dev/null 2>&1; then
    echo "🎉 Installation successful!"
    echo ""
    echo "📖 Usage examples:"
    echo "  $TOOL_NAME -d                    # Detect ports"
    echo "  $TOOL_NAME -i                    # Interactive mode"
    echo "  $TOOL_NAME -c \"ps -A\"           # Execute command"
    echo "  $TOOL_NAME -p COM58 -c \"dmesg\"   # Specify port"
    echo ""
    echo "⚙️  Configuration:"
    echo "  Config file: ~/.wsl-serial/config.ini (auto-created with comments)"
    echo "  Edit config: vim ~/.wsl-serial/config.ini"
    echo ""
    echo "💡 You can now use '$TOOL_NAME' instead of 'python3 wsl_serial.py'"
else
    echo "❌ Installation failed. Please check your PATH includes $INSTALL_DIR"
    exit 1
fi

# Create bash alias 'si' for quick interactive access (default: yes)
echo ""
read -p "🤔 Create shortcut 'si' for interactive mode (si = wsl-serial -i)? [Y/n]: " -n 1 -r
echo
if [[ ! $REPLY =~ ^[Nn]$ ]]; then
    BASHRC_FILE="$HOME/.bashrc"

    # Also offer the long-form alias for consistency
    if ! grep -q "# WSL Serial Tool aliases" "$BASHRC_FILE" 2>/dev/null; then
        cat >> "$BASHRC_FILE" << 'EOF'

# WSL Serial Tool aliases
alias serial='wsl-serial'
alias si='wsl-serial -i'  # Super short for interactive
EOF
        echo "✅ Added 'si' (and 'serial') aliases to $BASHRC_FILE"
    else
        # ensure 'si' exists even if an older block is present
        if ! grep -q "alias si=" "$BASHRC_FILE" 2>/dev/null; then
            echo "alias si='wsl-serial -i'  # Super short for interactive" >> "$BASHRC_FILE"
            echo "✅ Added 'si' alias to $BASHRC_FILE"
        else
            echo "ℹ️  'si' alias already exists in $BASHRC_FILE"
        fi
    fi
    echo ""
    echo "🔄 Run 'source ~/.bashrc' or restart your terminal, then:"
    echo "  si                 # Interactive mode (super short)"
    echo "  serial -d          # Detect ports"
else
    echo "⏭️  Skipped alias setup"
fi

echo ""
echo "======================================================"
echo "🎉 Installation complete!"
echo "======================================================"
echo ""
echo "⚠️  Important: If this is a new terminal, run:"
echo "   source ~/.bashrc"
echo ""
echo "💡 If you see Python version errors, run:"
echo "   sudo ./setup_python_env.sh"
echo ""
echo "🐛 Happy debugging!"
