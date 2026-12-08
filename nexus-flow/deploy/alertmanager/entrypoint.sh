#!/bin/sh
# 有 ALERT_WEBHOOK_URL 时生成 webhook receiver；否则使用挂载的 no-op 配置。
set -eu

config=/etc/alertmanager/alertmanager.yml

if [ -n "${ALERT_WEBHOOK_URL:-}" ]; then
  cat > /tmp/alertmanager.yml <<EOF
global:
  resolve_timeout: 5m
route:
  receiver: webhook
  group_by: ["alertname"]
  group_wait: 30s
  group_interval: 5m
  repeat_interval: 4h
receivers:
  - name: webhook
    webhook_configs:
      - url: "${ALERT_WEBHOOK_URL}"
        send_resolved: true
EOF
  config=/tmp/alertmanager.yml
fi

exec /bin/alertmanager --config.file="$config" --storage.path=/alertmanager
