# Deploy — Linux system-mode systemd (RPi)

Assumes:
- Repo at `/home/pi/dev/weight-coach` (adjust unit files if your user isn't `pi`)
- Venv at `api/.venv/`
- `.env` at repo root

```bash
cd ~/dev/weight-coach/api
python -m venv .venv
source .venv/bin/activate
pip install -e .
cd ../web && npm install && npm run build
```

## Run on boot (system services — reliable on headless Pi)

These are **system-scoped** units (like bus-watchdog), not user-scoped. This is important on Raspberry Pi OS where user-mode systemd sometimes fails to come up cleanly at boot.

```bash
# 1. Install unit files
sudo cp deploy/weight-coach-*.service deploy/weight-coach-*.timer /etc/systemd/system/
sudo systemctl daemon-reload

# 2. Enable + start everything
sudo systemctl enable --now \
    weight-coach-api.service \
    weight-coach-worker.service \
    weight-coach-bot.service \
    weight-coach-backup.timer
```

Reboot to verify:
```bash
sudo reboot
# after it comes back:
sudo systemctl status weight-coach-api weight-coach-worker weight-coach-bot
```

All three should be `active (running)`.

## Migrating from the old user-mode setup

If you previously enabled these under `systemctl --user`, disable them first:

```bash
systemctl --user disable --now weight-coach-api weight-coach-worker weight-coach-bot weight-coach-backup.timer 2>/dev/null || true
rm -f ~/.config/systemd/user/weight-coach-*.service ~/.config/systemd/user/weight-coach-*.timer
systemctl --user daemon-reload
# Optional (only if nothing else needs it):
# sudo loginctl disable-linger $USER
```

Then follow the "Run on boot" steps above.

## Check status / follow logs

```bash
sudo systemctl status weight-coach-api.service
sudo systemctl status weight-coach-worker.service
sudo systemctl status weight-coach-bot.service

# Follow live logs from any service:
sudo journalctl -u weight-coach-worker.service -f
sudo journalctl -u weight-coach-bot.service -f

# See the last N lines including crashes:
sudo journalctl -u weight-coach-api.service -n 200 --no-pager
```

Also file-based logs at `.run/*.log` inside the repo:
```bash
tail -n 200 ~/dev/weight-coach/.run/api.log
tail -n 200 ~/dev/weight-coach/.run/worker.log
tail -n 200 ~/dev/weight-coach/.run/bot.log
```

## After a code change

```bash
cd ~/dev/weight-coach
git pull
source api/.venv/bin/activate
pip install -e ./api    # if dependencies changed
sudo systemctl restart weight-coach-api weight-coach-worker weight-coach-bot
```

If the UI changed:
```bash
cd ~/dev/weight-coach/web && npm run build
sudo systemctl restart weight-coach-api
```

If a unit file changed:
```bash
cd ~/dev/weight-coach
sudo cp deploy/weight-coach-*.service deploy/weight-coach-*.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl restart weight-coach-api weight-coach-worker weight-coach-bot
```

## Scale sniffer — Pi Zero W

A separate **Raspberry Pi Zero W v1.1** receives serial data tapped from the
Cleverio scale. A reading has been captured successfully. This is separate from
the application services above: no sniffer unit is shipped by this repository,
and automatic ingestion into weight-coach is not yet verified.

### Hosts and SSH

- Application host: `hallway-server.local`, last observed at `192.168.68.109`,
  SSH user `pi`.
- Sniffer: `scale-sniffer.local`, last observed at `192.168.68.162`.
  Use the username configured when provisioning its SD card; it has not been
  recorded here.
- Confirm current IPs in Deco; these are not documented DHCP reservations.

From the Mac, replacing `SNIFFER_USER` with the configured username:

```bash
ssh SNIFFER_USER@192.168.68.162

# If the sniffer cannot be reached directly, use the application host:
ssh -J pi@hallway-server.local SNIFFER_USER@192.168.68.162
```

The Mac could reach hallway-server, but initial attempts to reach the sniffer
failed with an incomplete ARP entry. Later, hallway-server successfully pinged
`.162`, and SSH access to the sniffer was confirmed. Slow boot/network startup
was suspected, but the cause was not established. There was no evidence requiring
an SD-card reflash or SSH reconfiguration.

### If Deco says online but SSH fails

The original Zero W requires **2.4 GHz Wi-Fi** and WPA2-compatible security, not a
WPA3-only network. Allow several minutes after boot before changing configuration.

1. Confirm the current address and online status in Deco. Check main/guest network
   membership, Device Isolation if available, and the connected mesh node.
2. Test from hallway-server to distinguish a Mac-specific path issue:

   ```bash
   ssh pi@hallway-server.local
   ping -c 3 -W 1 192.168.68.162
   ip neigh show 192.168.68.162
   nc -vz -w 5 192.168.68.162 22
   ```

   An incomplete/failed neighbour entry indicates address resolution is failing;
   disabling SSH alone does not normally cause that. A refused TCP connection
   usually means no listener or an explicit rejection; a timeout is inconclusive.
3. Once logged into the sniffer, inspect boot, service and power health:

   ```bash
   systemd-analyze
   systemctl --failed
   vcgencmd get_throttled
   ```

   `throttled=0x0` means no current or historical undervoltage/throttling flags
   were recorded. Inspect the boot journal if startup delays persist.

### Preserve the working UART setup

Disabling Bluetooth with `dtoverlay=disable-bt` and disabling `hciuart` are common
steps when dedicating the primary UART to GPIO; they should not disable Wi-Fi or
SSH. However, the original setup script has not been located or reviewed. Do not
apply replacement UART settings blindly.

Before reproducing the setup, record the working configuration from the sniffer:

- OS version, setup script and any systemd service/capture command.
- Boot configuration (`/boot/firmware/config.txt` on newer Raspberry Pi OS, or
  `/boot/config.txt` on older images), including UART overlays.
- Serial-console configuration and the serial device actually used.
- Baud rate, data bits, parity, stop bits, exact pad/GPIO mapping and signal voltage.
- A raw frame correlated with the weight shown on the scale.

Keep the tap receive-only, with common GND and Pi TX disconnected. Verify the
signal is 3.3 V compatible; Pi GPIO is not 5 V tolerant. Scale-pad RX/TX labels
alone are not sufficient to determine the direction of the tapped traffic.
See the [local capture status](../README.md#local-scale-capture--uart) for the
remaining decoding and ingestion work.

## Generating VAPID keys (only needed for browser Web Push — Discord is easier)

```bash
cd web && npx web-push generate-vapid-keys
```

Paste into `.env` as `VAPID_PUBLIC_KEY` / `VAPID_PRIVATE_KEY`, restart api + worker.
