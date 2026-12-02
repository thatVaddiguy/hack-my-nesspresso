#!/usr/bin/env bash
# Turn a Raspberry Pi into an always-on coffee dashboard.
#
#   git clone <this repo> ~/hack-my-nesspresso && cd ~/hack-my-nesspresso
#   ./deploy/pi/setup.sh            # real machine over Bluetooth, kiosk on the attached monitor
#   ./deploy/pi/setup.sh --demo     # simulated machine (try it before the machine is in range)
#   ./deploy/pi/setup.sh --no-kiosk # hub only (headless Pi; open the dashboard from any device)
#
# Needs Raspberry Pi OS Bookworm (or newer) with desktop for the kiosk; Lite works with --no-kiosk.
# Safe to re-run: every step checks before it changes anything.
set -euo pipefail

DEMO=0
KIOSK=1
PORT=8077
for arg in "$@"; do
  case "$arg" in
    --demo) DEMO=1 ;;
    --no-kiosk) KIOSK=0 ;;
    --port=*) PORT="${arg#*=}" ;;
    -h|--help) sed -n '2,12p' "$0"; exit 0 ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
URL="http://localhost:${PORT}/kiosk"
say() { printf '\n\033[1;33m☕ %s\033[0m\n' "$*"; }
[ "$(id -u)" -eq 0 ] && { echo "Run as your normal user (the script uses sudo where needed)."; exit 1; }

# ------------------------------------------------------------------ 1. Docker
if ! command -v docker >/dev/null 2>&1; then
  say "Installing Docker (official convenience script)…"
  curl -fsSL https://get.docker.com | sudo sh
fi
if ! id -nG "$USER" | grep -qw docker; then
  sudo usermod -aG docker "$USER"
  say "Added $USER to the docker group (takes effect at next login; using sudo for now)."
fi
DOCKER="docker"; docker info >/dev/null 2>&1 || DOCKER="sudo docker"

# ------------------------------------------------------------------ 2. Bluetooth on the host
say "Making sure Bluetooth is on…"
if ! command -v bluetoothctl >/dev/null 2>&1; then sudo apt-get update -qq && sudo apt-get install -y bluez; fi
sudo systemctl enable --now bluetooth
command -v rfkill >/dev/null 2>&1 && sudo rfkill unblock bluetooth || true

# ------------------------------------------------------------------ 3. Config
cd "$REPO"
if [ ! -f .env ]; then
  cp .env.example .env
  TZ_HOST="$(timedatectl show -p Timezone --value 2>/dev/null || cat /etc/timezone 2>/dev/null || echo Etc/UTC)"
  sed -i "s|^TZ=.*|TZ=${TZ_HOST}|" .env
fi
sed -i "s|^NESPRESSO_DEMO=.*|NESPRESSO_DEMO=${DEMO}|; s|^PORT=.*|PORT=${PORT}|" .env
mkdir -p data

# ------------------------------------------------------------------ 4. Start the hub
if grep -q '^NESPRESSO_IMAGE=.' .env; then
  say "Pulling the prebuilt hub image…"
  $DOCKER compose pull && $DOCKER compose up -d
else
  say "Building and starting the hub container (first build on a Pi takes a few minutes)…"
  $DOCKER compose up -d --build
fi
printf 'Waiting for the hub'
for _ in $(seq 1 60); do
  curl -fs "http://localhost:${PORT}/healthz" >/dev/null && break
  printf '.'; sleep 2
done
echo
curl -fs "http://localhost:${PORT}/healthz" >/dev/null || { echo "Hub did not come up; check: $DOCKER compose logs"; exit 1; }

# ------------------------------------------------------------------ 5. Kiosk browser
if [ "$KIOSK" -eq 1 ]; then
  say "Setting up the full-screen kiosk…"
  CHROMIUM="$(command -v chromium-browser || command -v chromium || true)"
  if [ -z "$CHROMIUM" ]; then
    sudo apt-get install -y chromium-browser 2>/dev/null || sudo apt-get install -y chromium
    CHROMIUM="$(command -v chromium-browser || command -v chromium)"
  fi

  mkdir -p "$HOME/.local/bin"
  cat > "$HOME/.local/bin/coffee-kiosk" <<EOF
#!/usr/bin/env bash
# Launched at desktop login. One instance only; waits for the hub, then opens the kiosk.
exec 9>/tmp/coffee-kiosk.lock
flock -n 9 || exit 0
for _ in \$(seq 1 90); do curl -fs "http://localhost:${PORT}/healthz" >/dev/null && break; sleep 2; done
# keep the screen awake under X11 (Wayland: handled by raspi-config blanking setting)
command -v xset >/dev/null && [ -n "\${DISPLAY:-}" ] && { xset s off; xset -dpms; xset s noblank; } 2>/dev/null
command -v unclutter >/dev/null && [ -n "\${DISPLAY:-}" ] && (unclutter -idle 1 &)
while true; do   # relaunch if the browser ever exits or crashes
  "$CHROMIUM" --kiosk --noerrdialogs --disable-infobars --disable-session-crashed-bubble \\
    --disable-features=Translate --check-for-update-interval=31536000 --password-store=basic \\
    --ozone-platform-hint=auto --user-data-dir="\$HOME/.config/coffee-kiosk" "${URL}"
  sleep 5
done
EOF
  chmod +x "$HOME/.local/bin/coffee-kiosk"

  # XDG autostart works for LXDE/X11 and Pi OS's labwc/wayfire sessions; the lock prevents doubles
  mkdir -p "$HOME/.config/autostart"
  cat > "$HOME/.config/autostart/coffee-kiosk.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Coffee dashboard
Exec=$HOME/.local/bin/coffee-kiosk
X-GNOME-Autostart-enabled=true
EOF
  if [ -d "$HOME/.config/labwc" ] || command -v labwc >/dev/null 2>&1; then
    mkdir -p "$HOME/.config/labwc"
    touch "$HOME/.config/labwc/autostart"
    grep -q coffee-kiosk "$HOME/.config/labwc/autostart" || echo "$HOME/.local/bin/coffee-kiosk &" >> "$HOME/.config/labwc/autostart"
  fi
  if [ -f "$HOME/.config/wayfire.ini" ] && ! grep -q coffee-kiosk "$HOME/.config/wayfire.ini"; then
    if grep -q '^\[autostart\]' "$HOME/.config/wayfire.ini"; then
      sed -i "/^\[autostart\]/a coffee = $HOME/.local/bin/coffee-kiosk" "$HOME/.config/wayfire.ini"
    else
      printf '\n[autostart]\ncoffee = %s\n' "$HOME/.local/bin/coffee-kiosk" >> "$HOME/.config/wayfire.ini"
    fi
  fi
  command -v unclutter >/dev/null 2>&1 || sudo apt-get install -y unclutter >/dev/null 2>&1 || true

  if command -v raspi-config >/dev/null 2>&1; then
    sudo raspi-config nonint do_blanking 1 || true          # never blank the screen
    sudo raspi-config nonint do_boot_behaviour B4 || true   # boot to desktop, auto-login
  fi
  say "Kiosk installed. It starts automatically after reboot (or run: ~/.local/bin/coffee-kiosk &)"
fi

IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
say "Done!"
cat <<EOF
  Dashboard (any device on your Wi-Fi):  http://${IP:-<pi-ip>}:${PORT}/
  Wall display:                          http://${IP:-<pi-ip>}:${PORT}/kiosk
  Logs:                                  $DOCKER compose -f $REPO/docker-compose.yml logs -f
  Find your machine:                     $DOCKER compose -f $REPO/docker-compose.yml exec nespresso-hub python -m nespresso_hub.ble scan
  Switch demo → real machine:            $0     (without --demo)

  ⚠ Keep $REPO/data/keys.json: Nespresso machines only have ~25 pairing slots.
EOF
if [ "$KIOSK" -eq 1 ]; then echo "  Reboot now to start the kiosk:          sudo reboot"; fi
