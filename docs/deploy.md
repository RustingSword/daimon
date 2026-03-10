# 部署指南（VPS / systemd）

## 1. 准备目录与用户

```bash
sudo useradd -r -s /usr/sbin/nologin daimon
sudo mkdir -p /opt/daimon /etc/daimon /var/lib/daimon /var/log/daimon
sudo chown -R daimon:daimon /opt/daimon /var/lib/daimon /var/log/daimon
```

## 2. 上传代码与安装依赖

你可以使用一键安装脚本（推荐）：

```bash
sudo /opt/daimon/scripts/install.sh
```

或手动安装：

```bash
sudo -u daimon git clone <YOUR_REPO_URL> /opt/daimon
cd /opt/daimon
python3 -m venv .venv
. .venv/bin/activate
pip install -U pip
pip install -e .
```

## 3. 配置

```bash
sudo cp /opt/daimon/config.sample.yaml /etc/daimon/config.yaml
sudo cp /opt/daimon/.env.example /etc/daimon/daimon.env
sudo chown daimon:daimon /etc/daimon/config.yaml /etc/daimon/daimon.env
```

编辑 `/etc/daimon/config.yaml` 和 `/etc/daimon/daimon.env`，填入 Telegram token、workspace 路径等。

> 建议将敏感信息写入 `/etc/daimon/daimon.env`，systemd 会自动加载。

## 4. 安装 systemd 服务

```bash
sudo cp /opt/daimon/deploy/daimon.service /etc/systemd/system/daimon.service
sudo systemctl daemon-reload
sudo systemctl enable daimon
sudo systemctl start daimon
```

## 7. 测试（可选）

```bash
/opt/daimon/scripts/smoke_test.sh
```

## 5. 查看日志

```bash
sudo journalctl -u daimon -f
# 或者查看文件日志（若配置了 logging.file）
ls -la /var/log/daimon
```

## 6. Webhook（可选）

若使用 webhook：

- 端口默认 `8080`，可通过 `WEBHOOK_PORT` 或 `config.yaml` 修改
- 令牌通过 `WEBHOOK_TOKEN` 设置，客户端需在请求头带 `X-Webhook-Token`

示例：

```bash
curl -X POST http://your-host:8080/webhook \
  -H "X-Webhook-Token: <token>" \
  -H "Content-Type: application/json" \
  -d '{"chat_id":"<chat_id>","message":"hello from webhook"}'
```
