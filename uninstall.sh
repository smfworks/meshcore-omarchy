#!/usr/bin/env bash
# Remove MeshCore for Omarchy. Messages, config and maps are kept unless --purge.
set -euo pipefail

data="${XDG_DATA_HOME:-$HOME/.local/share}/mcx"
units="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
purge=0
[[ ${1:-} == --purge ]] && purge=1

systemctl --user disable --now mcxd.service 2>/dev/null || true
[[ -x $HOME/.local/bin/mcx ]] && "$HOME/.local/bin/mcx" omarchy remove || true
rm -f "$units/mcxd.service"
rm -rf "$units/mcxd.service.d"
systemctl --user daemon-reload
rm -f "$HOME/.local/bin/mcx" "$HOME/.local/bin/mcxd"
rm -rf "$data/venv" "$data/share"

if (( purge )); then
  rm -rf "$data" "${XDG_CONFIG_HOME:-$HOME/.config}/mcx" "${XDG_STATE_HOME:-$HOME/.local/state}/mcx"
  echo "Removed everything, including messages, config and offline maps."
else
  echo "Removed the app. Kept messages, config and maps in $data (use --purge to delete them)."
fi
if [[ -f /etc/udev/rules.d/70-meshcore.rules ]]; then
  echo "The udev rule is still installed: sudo rm /etc/udev/rules.d/70-meshcore.rules"
fi
