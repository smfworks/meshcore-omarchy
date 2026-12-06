#!/usr/bin/env bash
# Install MeshCore for Omarchy for the current user (no root needed).
#
#   ./install.sh               install or upgrade, start mcxd, add menu + bar widget
#   ./install.sh --no-desktop  skip the Omarchy menu, launcher and bar widget
#   ./install.sh --with-udev   also install the udev rule (runs sudo; asks first)
set -euo pipefail

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
data="${XDG_DATA_HOME:-$HOME/.local/share}/mcx"
venv="$data/venv"
share="$data/share"
bin="$HOME/.local/bin"
units="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
desktop=1
udev=0

for arg in "$@"; do
  case $arg in
    --no-desktop) desktop=0 ;;
    --with-udev) udev=1 ;;
    -h|--help) sed -n '2,7p' "$0"; exit 0 ;;
    *) echo "install.sh: unknown option $arg" >&2; exit 2 ;;
  esac
done

say() { printf '\033[1m==>\033[0m %s\n' "$*"; }

python3 - <<'PY' || { echo "install.sh: Python 3.12 or newer is required" >&2; exit 1; }
import sys
sys.exit(0 if sys.version_info >= (3, 12) else 1)
PY

say "Installing into $venv"
mkdir -p "$data" "$bin" "$units"
chmod 700 "$data"
[[ -x $venv/bin/python ]] || python3 -m venv "$venv"
"$venv/bin/python" -m pip install --quiet --upgrade pip
"$venv/bin/python" -m pip install --quiet --upgrade "$repo"
"$venv/bin/python" -m pip install --quiet --force-reinstall --no-deps "$repo"
ln -sf "$venv/bin/mcx" "$bin/mcx"
ln -sf "$venv/bin/mcxd" "$bin/mcxd"

mkdir -p "$share"
rm -rf "$share/plugin"
cp -r "$repo/omarchy/plugin" "$share/plugin"
cp "$repo/src/mcx/webui/icon.svg" "$share/icon.svg"

install -m 644 "$repo/packaging/systemd/mcxd.service" "$units/mcxd.service"

# Serial access. Arch uses uucp, Debian/Ubuntu dialout.
serial_group=""
for g in uucp dialout; do
  if getent group "$g" >/dev/null; then serial_group=$g; break; fi
done
dropin="$units/mcxd.service.d/serial-group.conf"
rm -f "$dropin"
if [[ -n $serial_group ]]; then
  if ! id -nG "$USER" | tr ' ' '\n' | grep -qx "$serial_group" && ! getent group "$serial_group" | cut -d: -f4 | tr ',' '\n' | grep -qx "$USER"; then
    say "You are not in the '$serial_group' group, so mcxd cannot open the radio."
    echo "    Fix with: sudo usermod -aG $serial_group $USER   (then log out and back in)"
    echo "    or re-run with --with-udev to grant access to the logged-in user."
  else
    manager_pid=$(systemctl show "user@$(id -u).service" --property=MainPID --value 2>/dev/null || true)
    gid=$(getent group "$serial_group" | cut -d: -f3)
    if [[ -n $manager_pid && $manager_pid != 0 ]] && ! grep -Eq "^Groups:.*\b$gid\b" "/proc/$manager_pid/status"; then
      # The systemd user manager started before you joined the group and will
      # not see it until it restarts (next reboot). Start mcxd through newgrp
      # until then; re-running install.sh after a reboot removes this.
      say "systemd --user predates your '$serial_group' membership; starting mcxd via newgrp"
      mkdir -p "$(dirname "$dropin")"
      cat >"$dropin" <<UNIT
[Service]
ExecStart=
ExecStart=/usr/bin/newgrp $serial_group
StandardInput=data
StandardInputText=exec $bin/mcxd
UNIT
    fi
  fi
fi

if (( udev )); then
  say "Installing the udev rule (sudo)"
  sudo install -m 644 "$repo/packaging/udev/70-meshcore.rules" /etc/udev/rules.d/70-meshcore.rules
  sudo udevadm control --reload
  sudo udevadm trigger --subsystem-match=tty
fi

systemctl --user daemon-reload
systemctl --user enable mcxd.service >/dev/null
systemctl --user restart mcxd.service

if (( desktop )) && command -v omarchy-plugin-enable >/dev/null; then
  say "Adding the Omarchy menu entry, launcher and bar widget"
  "$bin/mcx" omarchy install --share "$share"
fi

say "Done. mcxd is $(systemctl --user is-active mcxd)."
echo "    Open the app:  mcx open   (or Omarchy menu > MeshCore, or the bar icon)"
echo "    Offline map:   mcx maps download && mcx maps assets   (~20 GB for the US at zoom 15)"
