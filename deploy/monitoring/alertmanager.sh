#!/bin/sh
# Writes Alertmanager's settings from the same mail account that the service uses, then starts it.
set -eu
read_secret() { cat "/run/secrets/$1"; }
cat > /tmp/alertmanager.yml <<YAML
global:
  smtp_smarthost: '$(read_secret smtp_host):$(read_secret smtp_port)'
  smtp_from: '$(read_secret mail_from)'
  smtp_auth_username: '$(read_secret smtp_user)'
  smtp_auth_password_file: /run/secrets/smtp_password
route:
  receiver: email
  group_by: [alertname]
  group_wait: 30s
  repeat_interval: 12h
receivers:
  - name: email
    email_configs:
      - to: '$(read_secret alert_email)'
        send_resolved: true
YAML
exec /bin/alertmanager --config.file=/tmp/alertmanager.yml --storage.path=/alertmanager
