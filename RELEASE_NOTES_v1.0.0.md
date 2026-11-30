# Release v1.0.0 — First stable field release

Date: 2026-11-30

The fixed gateway is ready to deploy. This tag is the version to install. `v0.1.0` was the only previous git tag; `[0.2.0]` existed in the changelog without a tag.

## Highlights

- Store-and-forward OSM notes from the mesh, with `failed` status and `#osmretry` from the owning node
- GPS age and accuracy checks, including one warning when a node is stuck at 16-bit precision
- Arrival line on the note when the recent walk is clear; optional team label via `#osmuser`
- Read-only LAN dashboard on port 8080
- USB radio recovery: a mute local probe exits the process so systemd can reset that device and restart
- Offline manuals in `docs/manuals/`

## Install

```bash
git clone https://github.com/OSM-Notes/osm-mesh-notes-gateway.git
cd osm-mesh-notes-gateway
git checkout v1.0.0
sudo bash scripts/install_pi.sh
```

Configure `/var/lib/lora-osmnotes/.env` (`SERIAL_PORT`, `TZ`, `LORA_REGION=ANZ`), start the service, then from Meshtastic: `#osmstatus`.

Field nodes (T-Echo): LoRa region **ANZ**, same channel as the gateway, role `CLIENT`.

## Not in this release

- Pre-built `.img.xz` on GitHub Releases. Capture it from a golden Pi and upload it to this release; see `docs/SD_IMAGE_RELEASE.md`. Until then, flash Raspberry Pi OS and run `install_pi.sh`.

## Full changelog

See [CHANGELOG.md](CHANGELOG.md) section `[1.0.0]`.
