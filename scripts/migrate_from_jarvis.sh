#!/bin/bash
# Jarvis → Daimon 快速迁移脚本
# 用途：安全地从 Jarvis 迁移到 Daimon，复用所有数据

set -e  # 遇到错误立即退出

echo "=========================================="
echo "Jarvis → Daimon 迁移脚本"
echo "=========================================="
echo ""

# 颜色定义
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m' # No Color

# 检查 Jarvis 目录
if [ ! -d ~/jarvis ]; then
    echo -e "${RED}错误: ~/jarvis 目录不存在${NC}"
    exit 1
fi

# 检查 Daimon 目录
if [ ! -d ~/codes/daimon ]; then
    echo -e "${RED}错误: ~/codes/daimon 目录不存在${NC}"
    exit 1
fi

# 1. 备份 Jarvis 数据
echo -e "${YELLOW}步骤 1/6: 备份 Jarvis 数据...${NC}"
BACKUP_FILE=~/jarvis_backup_$(date +%Y%m%d_%H%M%S).tar.gz
if [ -d ~/.jarvis ]; then
    tar -czf "$BACKUP_FILE" ~/.jarvis/
    echo -e "${GREEN}✓ 备份完成: $BACKUP_FILE${NC}"
else
    echo -e "${YELLOW}⚠ ~/.jarvis 目录不存在，跳过备份${NC}"
fi

# 2. 停止 Jarvis 服务
echo -e "${YELLOW}步骤 2/6: 停止 Jarvis 服务...${NC}"
cd ~/jarvis
if ./scripts/run.sh status | grep -q "running"; then
    ./scripts/run.sh stop
    sleep 2
    echo -e "${GREEN}✓ Jarvis 已停止${NC}"
else
    echo -e "${YELLOW}⚠ Jarvis 未运行${NC}"
fi

# 3. 复制 .env 文件
echo -e "${YELLOW}步骤 3/6: 配置 .env 文件...${NC}"
cd ~/codes/daimon

if [ -f ~/jarvis/.env ]; then
    # 复制 .env
    cp ~/jarvis/.env ~/codes/daimon/.env

    # 自动替换路径变量
    sed -i 's/JARVIS_DB_PATH=/DAIMON_DB_PATH=/g' .env
    sed -i 's/JARVIS_SESSION_DIR=/DAIMON_SESSION_DIR=/g' .env
    sed -i 's/JARVIS_LOG_FILE=/DAIMON_LOG_FILE=/g' .env
    sed -i 's/JARVIS_LOG_LEVEL=/DAIMON_LOG_LEVEL=/g' .env

    # 添加 DAIMON_MEMORY_DB_PATH（如果不存在）
    if ! grep -q "DAIMON_MEMORY_DB_PATH" .env; then
        echo "" >> .env
        echo "# Memory database" >> .env
        echo "DAIMON_MEMORY_DB_PATH=~/.jarvis/memory.sqlite" >> .env
    fi

    # 更新路径为 ~/.jarvis（复用数据）
    sed -i 's|DAIMON_DB_PATH=.*|DAIMON_DB_PATH=~/.jarvis/jarvis.db|g' .env
    sed -i 's|DAIMON_SESSION_DIR=.*|DAIMON_SESSION_DIR=~/.jarvis/sessions|g' .env
    sed -i 's|DAIMON_LOG_FILE=.*|DAIMON_LOG_FILE=~/.jarvis/jarvis.log|g' .env
    sed -i 's|DAIMON_MEMORY_DB_PATH=.*|DAIMON_MEMORY_DB_PATH=~/.jarvis/memory.sqlite|g' .env

    echo -e "${GREEN}✓ .env 文件已配置（复用 Jarvis 数据）${NC}"
else
    echo -e "${RED}错误: ~/jarvis/.env 不存在${NC}"
    echo "请手动创建 ~/codes/daimon/.env 文件"
    exit 1
fi

# 4. 检查配置文件
echo -e "${YELLOW}步骤 4/6: 检查配置文件...${NC}"
if [ -f ~/codes/daimon/config.yaml ]; then
    echo -e "${GREEN}✓ config.yaml 存在${NC}"

    # 检查是否需要更新 memory.db_path
    if grep -q "db_path.*daimon" config.yaml; then
        echo -e "${YELLOW}⚠ 建议手动检查 config.yaml 中的 db_path 配置${NC}"
        echo "  应该指向: ~/.jarvis/memory.sqlite"
    fi
else
    echo -e "${RED}错误: config.yaml 不存在${NC}"
    exit 1
fi

# 5. 验证数据文件
echo -e "${YELLOW}步骤 5/6: 验证数据文件...${NC}"
if [ -f ~/.jarvis/memory.sqlite ]; then
    echo -e "${GREEN}✓ Memory 数据库存在${NC}"
else
    echo -e "${YELLOW}⚠ Memory 数据库不存在${NC}"
fi

if [ -d ~/.jarvis/lite_sessions ]; then
    SESSION_COUNT=$(ls -1 ~/.jarvis/lite_sessions/*.json 2>/dev/null | wc -l)
    echo -e "${GREEN}✓ Session 目录存在 ($SESSION_COUNT 个 session)${NC}"
else
    echo -e "${YELLOW}⚠ Session 目录不存在${NC}"
fi

# 6. 提示下一步
echo ""
echo -e "${GREEN}=========================================="
echo "迁移准备完成！"
echo "==========================================${NC}"
echo ""
echo "下一步操作："
echo ""
echo "1. 检查配置（可选）："
echo "   nano ~/codes/daimon/.env"
echo "   nano ~/codes/daimon/config.yaml"
echo ""
echo "2. 启动 Daimon（前台测试）："
echo "   cd ~/codes/daimon"
echo "   python -m daimon"
echo ""
echo "3. 或者后台运行："
echo "   cd ~/codes/daimon"
echo "   ./scripts/run.sh start"
echo ""
echo "4. 查看日志："
echo "   tail -f ~/.jarvis/jarvis.log"
echo ""
echo "5. 如果需要回滚到 Jarvis："
echo "   cd ~/jarvis"
echo "   ./scripts/run.sh start"
echo ""
echo -e "${YELLOW}备份文件: $BACKUP_FILE${NC}"
echo ""
