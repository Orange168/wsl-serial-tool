#!/bin/bash
# WSL Serial Tool - Python 环境升级脚本
# 用途：将系统 Python 从 3.6 升级到 3.8+（不影响现有环境）

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;36m'
NC='\033[0m'

echo -e "${BLUE}╔════════════════════════════════════════════╗${NC}"
echo -e "${BLUE}║  WSL Serial Tool - Python 环境升级脚本   ║${NC}"
echo -e "${BLUE}╚════════════════════════════════════════════╝${NC}"
echo ""
echo "功能：安装 Python 3.8+ (不影响现有 Python 3.6)"
echo ""

# 检查权限
if [[ $EUID -ne 0 ]]; then
    echo -e "${YELLOW}⚠️  需要 root 权限，请使用 sudo 运行${NC}"
    exit 1
fi

# 检查当前 Python 版本
echo "🔍 检查当前 Python 环境..."
CURRENT_PYTHON=$(python3 --version 2>&1)
echo "   系统 Python3: $CURRENT_PYTHON"

# 检查是否已有 Python 3.7+
PYTHON_CMD=""
for py_ver in python3.10 python3.9 python3.8 python3.7; do
    if command -v $py_ver &> /dev/null; then
        PYTHON_CMD="$py_ver"
        PY_VER=$($py_ver --version 2>&1)
        echo -e "${GREEN}   ✅ 已安装 $PY_VER${NC}"
        echo ""
        echo "系统已有合适的 Python 版本，无需安装。"
        echo ""
        echo "如果工具仍有问题，请运行安装脚本："
        echo "   ./install.sh"
        exit 0
    fi
done

echo -e "${YELLOW}   ⚠️  未找到 Python 3.7+ 版本，准备安装 Python 3.8${NC}"
echo ""

# 询问是否继续
read -p "是否继续安装 Python 3.8？(y/N): " -n 1 -r
echo ""
if [[ ! $REPLY =~ ^[Yy]$ ]]; then
    echo "已取消"
    exit 0
fi

# ==================== 配置国内镜像源 ====================
echo ""
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo "📦 配置软件源"
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"

# 检查是否使用国内镜像
if ! grep -q "mirrors.aliyun.com\|mirrors.tuna.tsinghua.edu.cn\|mirrors.ustc.edu.cn" /etc/apt/sources.list 2>/dev/null; then
    echo ""
    echo "当前使用国外软件源，下载速度可能较慢。"
    read -p "🌏 是否切换到阿里云国内镜像？(Y/n): " -n 1 -r
    echo ""
    
    if [[ ! $REPLY =~ ^[Nn]$ ]]; then
        # 备份原配置
        if [ ! -f /etc/apt/sources.list.bak ]; then
            cp /etc/apt/sources.list /etc/apt/sources.list.bak
            echo -e "${GREEN}   💾 已备份原配置到 /etc/apt/sources.list.bak${NC}"
        fi
        
        # 检测 Ubuntu 版本
        if [ -f /etc/os-release ]; then
            . /etc/os-release
            case $VERSION_ID in
                "20.04") CODENAME="focal" ;;
                "18.04") CODENAME="bionic" ;;
                "22.04") CODENAME="jammy" ;;
                *) CODENAME="focal"; echo "   未识别版本，使用 focal (20.04)" ;;
            esac
            
            tee /etc/apt/sources.list > /dev/null << EOF
# 阿里云镜像源（由 WSL Serial Tool 自动配置）
deb https://mirrors.aliyun.com/ubuntu/ $CODENAME main restricted universe multiverse
deb https://mirrors.aliyun.com/ubuntu/ $CODENAME-security main restricted universe multiverse
deb https://mirrors.aliyun.com/ubuntu/ $CODENAME-updates main restricted universe multiverse
deb https://mirrors.aliyun.com/ubuntu/ $CODENAME-backports main restricted universe multiverse

# 原配置已备份到 /etc/apt/sources.list.bak
# 恢复命令: sudo cp /etc/apt/sources.list.bak /etc/apt/sources.list
EOF
            echo -e "${GREEN}   ✅ 已切换到阿里云镜像源${NC}"
        fi
    fi
else
    echo -e "${GREEN}   ✅ 已使用国内镜像源${NC}"
fi

# ==================== 安装 Python 3.8 ====================
echo ""
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo "📥 安装 Python 3.8"
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo ""
echo "正在更新软件包列表..."
apt-get update -qq

echo "正在安装 Python 3.8（约需 1-3 分钟）..."
apt-get install -y python3.8 python3.8-distutils

# 验证安装
if command -v python3.8 &> /dev/null; then
    PY38_VERSION=$(python3.8 --version 2>&1)
    echo ""
    echo -e "${GREEN}✅ 安装成功: $PY38_VERSION${NC}"
else
    echo ""
    echo -e "${RED}❌ 安装失败${NC}"
    exit 1
fi

# ==================== 配置工具 ====================
echo ""
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo "🔧 配置串口工具"
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"

SOURCE_FILE="$SCRIPT_DIR/wsl_serial.py"
if [ -f "$SOURCE_FILE" ]; then
    # 备份原文件
    if [ ! -f "$SOURCE_FILE.py36_bak" ]; then
        cp "$SOURCE_FILE" "$SOURCE_FILE.py36_bak"
        echo -e "${GREEN}   💾 已备份原文件${NC}"
    fi
    
    # 修改 shebang 使用 Python 3.8
    sed -i "1s|.*|#!/usr/bin/env python3.8|" "$SOURCE_FILE"
    chmod +x "$SOURCE_FILE"
    echo -e "${GREEN}   ✅ 已配置工具使用 Python 3.8${NC}"
else
    echo -e "${YELLOW}   ⚠️  未找到 wsl_serial.py，请手动配置${NC}"
fi

# ==================== 完成 ====================
echo ""
echo -e "${BLUE}╔════════════════════════════════════════════╗${NC}"
echo -e "${BLUE}║             🎉 升级完成！                 ║${NC}"
echo -e "${BLUE}╚════════════════════════════════════════════╝${NC}"
echo ""
echo "📊 环境信息："
echo "   • 原系统 Python: $CURRENT_PYTHON (保持不变)"
echo "   • 新安装版本: $(python3.8 --version)"
echo "   • 工具将使用: Python 3.8"
echo ""
echo "📖 下一步："
echo "   1. 运行安装脚本: ./install.sh"
echo "   2. 开始使用: serial -d"
echo ""
echo "🔄 恢复选项："
echo "   • 恢复工具: cp wsl_serial.py.py36_bak wsl_serial.py"
echo "   • 恢复软件源: sudo cp /etc/apt/sources.list.bak /etc/apt/sources.list"
echo ""
echo -e "${GREEN}✅ Python 环境已准备就绪！${NC}"
