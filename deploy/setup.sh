#!/bin/sh
# Asks for the settings of this server and creates its passwords. Safe to run again: existing values are kept.
set -eu
umask 077
cd "$(dirname "$0")"
mkdir -p secrets backups
save() { printf '%s' "$2" > "secrets/$1"; chmod 444 "secrets/$1"; } # The 700 folder protects them on the host.
ask() { # name, question, default
  [ -e "secrets/$1" ] && return
  printf '%s%s: ' "$2" "${3:+ [$3]}"
  read -r answer
  save "$1" "${answer:-$3}"
}
ask_hidden() {
  [ -e "secrets/$1" ] && return
  printf '%s: ' "$2"
  stty -echo 2>/dev/null || true
  read -r answer
  stty echo 2>/dev/null || true
  echo
  save "$1" "$answer"
}
for name in db_admin_password db_owner_password db_app_password grafana_password; do
  [ -e "secrets/$name" ] || save "$name" "$(openssl rand -hex 24)"
done
ask domain "Domain that points to this server, such as app.example.com" ""
[ -e secrets/public_url ] || save public_url "https://$(cat secrets/domain)"
ask smtp_host "SMTP server for sending email" ""
ask smtp_port "SMTP port" "587"
ask smtp_user "SMTP user" ""
ask_hidden smtp_password "SMTP password (hidden)"
ask mail_from "Sender address" "no-reply@$(cat secrets/domain)"
ask_hidden anthropic_api_key "Anthropic API key (hidden, empty to start without AI)"
ask alert_email "Address that gets warnings when something is wrong" "$(cat secrets/smtp_user)"
ask ai_monthly_limit_usd "Most you will spend on AI per month, in US dollars" "50"
ask signups_open "Let anyone sign up? true or false" "true"
[ -e secrets/reviewed_products ] || save reviewed_products ""
echo "Settings are in deploy/secrets. To change one, delete its file and run this again."
