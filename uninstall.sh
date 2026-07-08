#!/usr/bin/env bash
# Revierte lo que hizo install.sh.
set -euo pipefail

DAEMON_DST="$HOME/.local/bin/corsair-mute-daemon.py"
RULE_DST="/etc/udev/rules.d/99-corsair-hs70.rules"
SERVICE_DST="$HOME/.config/systemd/user/corsair-mute.service"

say() { printf '\n\033[1;34m==>\033[0m %s\n' "$*"; }

say "Deteniendo y deshabilitando el servicio"
systemctl --user disable --now corsair-mute.service 2>/dev/null || true
rm -f "$SERVICE_DST"
systemctl --user daemon-reload || true

say "Borrando el daemon"
rm -f "$DAEMON_DST"

say "Borrando la regla udev (requiere sudo) y recargando"
sudo rm -f "$RULE_DST"
sudo udevadm control --reload-rules
sudo udevadm trigger

say "Desinstalado."
