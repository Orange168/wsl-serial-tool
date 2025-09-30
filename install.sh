#!/bin/bash
# WSL Serial Debug Tool - Global Installation Script

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TOOL_NAME="wsl-serial"
INSTALL_DIR="/usr/local/bin"
SOURCE_FILE="$SCRIPT_DIR/wsl_serial.py"

echo "🚀 Installing WSL Serial Debug Tool globally..."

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

# Optional: Create bash aliases
read -p "🤔 Do you want to create convenient aliases? (y/N): " -n 1 -r
echo
if [[ $REPLY =~ ^[Yy]$ ]]; then
    BASHRC_FILE="$HOME/.bashrc"
    
    echo "📝 Adding aliases to $BASHRC_FILE..."
    
    # Check if aliases already exist
    if ! grep -q "# WSL Serial Tool aliases" "$BASHRC_FILE" 2>/dev/null; then
        cat >> "$BASHRC_FILE" << 'EOF'

# WSL Serial Tool aliases
alias serial='wsl-serial'
alias si='wsl-serial -i'  # Super short for interactive
EOF
        echo "✅ Added aliases to $BASHRC_FILE"
        echo ""
        echo "🔄 Run 'source ~/.bashrc' or restart your terminal to use aliases:"
        echo "  serial -d          # Detect ports"
        echo "  serial -i          # Interactive mode"
        echo "  si                 # Super short interactive"
    else
        echo "ℹ️  Aliases already exist in $BASHRC_FILE"
    fi
fi

echo ""
echo "🎯 Installation complete! Happy debugging! 🐛"
