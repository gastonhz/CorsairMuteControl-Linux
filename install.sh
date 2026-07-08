#!/usr/bin/env bash
# Instalador idempotente del daemon de mute del Corsair HS70.
# Despliega los fuentes de este repo a sus ubicaciones finales y activa el servicio.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

DAEMON_SRC="$REPO_DIR/corsair-mute-daemon.py"
RULE_SRC="$REPO_DIR/99-corsair-hs70.rules"
SERVICE_SRC="$REPO_DIR/corsair-mute.service"

DAEMON_DST="$HOME/.local/bin/corsair-mute-daemon.py"
RULE_DST="/etc/udev/rules.d/99-corsair-hs70.rules"
SERVICE_DST="$HOME/.config/systemd/user/corsair-mute.service"

say() { printf '\n\033[1;34m==>\033[0m %s\n' "$*"; }
ok()  { printf '  \033[1;32m✓\033[0m %s\n' "$*"; }

# 1. Daemon en ~/.local/bin
say "Instalando el daemon en $DAEMON_DST"
install -D -m755 "$DAEMON_SRC" "$DAEMON_DST"
ok "daemon instalado"

# 2. Regla udev (requiere sudo)
say "Instalando la regla udev en $RULE_DST (requiere sudo)"
sudo install -D -m644 "$RULE_SRC" "$RULE_DST"
sudo udevadm control --reload-rules
sudo udevadm trigger
ok "regla udev instalada y recargada"

# 3. Servicio systemd --user
say "Instalando el servicio systemd --user en $SERVICE_DST"
install -D -m644 "$SERVICE_SRC" "$SERVICE_DST"
systemctl --user daemon-reload
systemctl --user enable --now corsair-mute.service
ok "servicio habilitado y arrancado"

# 4. Verificaciones
say "Verificaciones"
if [ -e /dev/corsair-hs70 ]; then
  ok "symlink: $(ls -l /dev/corsair-hs70 | sed 's/.* -> / -> /')"
  if command -v getfacl >/dev/null 2>&1; then
    if getfacl -p /dev/corsair-hs70 2>/dev/null | grep -q "user:$USER:rw"; then
      ok "ACL uaccess presente para $USER (rw)"
    else
      printf '  \033[1;33m!\033[0m ACL uaccess NO visible para %s. getfacl:\n' "$USER"
      getfacl -p /dev/corsair-hs70 2>/dev/null | sed 's/^/      /'
      echo "      (Si el headset está encendido y seguís sin acceso, revisá que la sesión"
      echo "       gráfica sea la activa: loginctl show-session \$XDG_SESSION_ID -p Active)"
    fi
  fi
else
  printf '  \033[1;33m!\033[0m /dev/corsair-hs70 no existe. ¿El headset está encendido?\n'
  echo "      Diagnóstico:  lsusb | grep -i corsair"
fi

echo
systemctl --user --no-pager status corsair-mute.service || true

echo
say "Listo. Para ver los toggles en vivo:"
echo "  journalctl --user -u corsair-mute.service -f"
