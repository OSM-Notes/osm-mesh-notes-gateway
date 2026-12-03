# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- Hardware bench `scripts/prueba_integracion.py` (`preflight`, `malla`, `perfil`, `reintento`) against a T-Echo on USB and the gateway Pi, using the OSM development server. It is not part of CI. Every command checks SSH, sudo, the development API, the dashboard, SQLite, and the T-Echo before it writes a radio or sends a command. The network cut uses iptables or, when that binary is absent, nftables. Commands go out on channel 0 to the whole channel; a direct message stays encrypted to the gateway key and the Heltec does not open it. A reply the T-Echo forwards still encrypted with the public Default key is decoded by the bench. Before each note the bench injects a fresh fix on osmnotes, because the open serial session can pause the radio's own broadcasts. The slow-channel warning is requested in the same session as the fix that opened a gap longer than two minutes; the USB port stays closed while that gap ages, because an open session makes this firmware emit another fix and the gap collapses. The 16-bit fix is also waited with the port closed: an open session pauses the broadcast, and an injected position does not carry precision bits. After that reboot the wait covers the minute this firmware stays quiet once USB is released, plus one broadcast interval. See spec §16.2.
- Field positions go out on a secondary channel `osmnotes` (public key `AQ==`, precision 32). Channel 0 stays the public preset so the frequency slot does not change. Firmware 2.7 otherwise raises the position intervals to 3600 s / 300 s on the next boot, and `#osmnote` is rejected as stale GPS. The field card writes that channel; a full 8-channel table writes nothing. After the radio reboots, the card checks that 60 s and 15 s stuck.
- The gateway radio is checked for the same channel on connect. A missing channel is a WARNING and a line on the LAN dashboard. It is not written by the process: `scripts/configurar_canal_gateway.sh` adds it with the CLI.
- `#osmhelp` explains how to add `osmnotes` from the app. A stale fix heard on the public channel says the channel is missing. A node whose public-channel positions are slower than `POS_MAX` gets one DM. The daily announcement defaults to on: "Puesto de notas OSM activo: escribe #osmhelp".
- A second Meshtastic USB radio can be identified from the LAN dashboard and, only after confirmation, set as a field reporter (region, `CLIENT`, 60 s position, secondary `osmnotes`). The gateway radio is not written from that card. A probe that sticks is abandoned.

### Changed
- The field manual and the pocket card say that an app "retry" on the outgoing channel message is not the gateway's receipt. The receipt is the direct message.
- `OSM_API_URL` selects the Notes API. The default stays the live API. The note link follows that server, so practice notes can go to `master.apis.dev.openstreetmap.org`.
- The dashboard map and the arrival line use only fixes heard on the gateway radio's `osmnotes` channel. A public-channel fix stays in the cache so a note can still be rejected as stale.
- A position packet with no `channel` key is channel 0, because `MessageToDict` drops zeros. The public-channel wording is used only when the gateway radio's own channel 0 is a default channel. The field card waits until the radio has rebooted before trusting 60 s and 15 s. The second stale-GPS DM is scheduled instead of slept on the receive thread. Modem preset names match firmware 2.7.26, including `LongTurbo` and `LongMod`.
- A stale-GPS rejection is followed by a second DM with the local time the last position was heard, its coordinates, and an OpenStreetMap link that opens that point.
- Command replies go out when the command is heard. The 30 s wait did not fix direct messages that failed because the node key was stale.

### Added
- `#osmforget` drops the sending node from the gateway radio, including its public key, after the reply is sent. The field radio still has to forget the gateway node. It is for a reflashed radio, not routine maintenance.

### Removed
- Prebuilt microSD image. `scripts/prepare_golden_pi.sh`, `scripts/build_sd_image.sh`, and `docs/SD_IMAGE_RELEASE.md` are gone. A gateway is installed with `git checkout` and `sudo bash scripts/install_pi.sh`.

## [1.0.0] - 2026-11-30

First stable release for field deployment. Package metadata, the spec header, and the published tag match this version. A prebuilt microSD image was not part of this tag.

### Added
- Arrival line on the OSM note when the in-memory track is a clear walk up to the pin (`approach_text`: eight cardinals and distance rounded to 10 m). The pin stays on the reporter. A short, drifted, fast, or jumped segment omits the line and still publishes the note. Field instructions: within about 10 steps just describe; otherwise walk closer or write distance and side.
- `#osmuser` sets an optional 16-character team label. It is snapshotted onto each new note and appended after the project attribution. It is not an OSM account name. The reply warns that the label is published.
- Dashboard map: notes, a 6-hour in-memory position track (not written to SQLite), and a local OpenMapTiles PMTiles archive when `MAP_PMTILES_PATH` exists. OpenFreeMap is the browser fallback. Admin steps are in `docs/manuals/admin.html`.
- Offline HTML manuals for the Pi admin, field reporters, and a live demo (`docs/manuals/`).
- `AGENTS.md` — short maintainer/agent contract (closed decisions, module map, verification).
- Report shortcuts (`#osmnote derrumbe` and five other field phrases) expand to a canonical sentence and keep any extra words.
- GPS accuracy from Meshtastic `precision_bits`, HDOP, or PDOP rejects a fix worse than `GPS_PRECISION_MAX_METERS` (default 100). Packets without those fields are unchanged.
- A node whose position stays at 16 bits gets one log line and one DM. `#osmnote` from that fix is rejected until the app reports a finer precision.
- Notes that exhaust permanent OSM retries move to status `failed`. `#osmretry` requeues the owner's notes from the mesh.
- Read-only LAN dashboard on port 8080 (queue, published notes, OSM reachability).
- Optional `OSM_OAUTH_TOKEN` so notes are attributed to an OSM account. Anonymous POST remains the default.
- `#osmlang` accepts whatever locale catalogs exist on disk. Hardware watchdog drop-in is documented and not enabled by default.
- If the gateway USB radio stops answering a local probe, the process exits. systemd resets that USB device and starts the service again. Silence on the mesh does not count.

### Changed
- Multi-part DM delays are now **3.0 s** between ACK parts and **3.5 s** between command-response parts (`notifications.py`), above the 2 s delay shipped in 0.2.0.
- `#osmhelp` LoRa region tip no longer says “Colombia/LATAM”; it matches `docs/spec.md` §5 (ANZ default for Colombia; not all LATAM; override with `LORA_REGION`).
- `docs/API.md` dry-run and note/message schemas aligned with implemented behavior (`sending`, no persisted mock OSM id).
- `DATA_DIR` creation failure no longer silently relocates to a temp path outside pytest.
- CI: removed the always-green optional mypy job; pre-commit keeps Black as the only formatter (no `ruff-format`).
- SQLite timestamps use timezone-aware UTC and an explicit `sqlite3` datetime adapter (Python 3.12+ deprecation).

### Fixed
- The exhausted-retry DM was dropped with "Data payload too big". With the stored error the Spanish notice is 234 bytes and the radio accepts 233, so it is split like the other long replies.
- Builtin generics (`set[str]`, `list[str]`) crashed imports on Python 3.8. Annotations in the i18n module and its tests use `typing.Set` and `typing.List`.

## [0.2.0] - 2026-08-12

### Added
- **Adoption pack**: `docs/ADOPTION.md`, `docs/ROADMAP.md`, `docs/FIELD_CARD.md`, and operational scripts (`health_check`, `mission_report`, `export_notes`, `backup_db`, daily backup timer).
- **Default LoRa region ANZ**: Colombia (and several LATAM countries per Meshtastic official table); configurable via `LORA_REGION`. Replaces incorrect US915 docs.
- **SD image tooling**: `scripts/prepare_golden_pi.sh`, `scripts/build_sd_image.sh`, and `docs/SD_IMAGE_RELEASE.md` (optional GitHub Release `.img.xz` upload).
- **Rich `#osmstatus`**: queue, today's sent/created counts, last send age, pending errors, DRY_RUN hint — usable from Meshtastic without SSH.
- **Canonical specification**: Rewrote `docs/spec.md` to document implemented behavior (GPS 120s, all commands, Meshtastic protobuf, store-and-forward rules). Added `docs/README.md` documentation index.
- **New Command**: `#osmnodes` command to list all known nodes in the mesh network, showing node ID, GPS coordinates, time since last seen, and number of times seen. Useful for validating mesh connectivity and device presence.
- **Project Attribution**: OSM notes now include attribution text ("Created via OSM Mesh Notes Gateway") at the end, translated to the user's current language preference.

### Fixed
- **Critical**: Text messages no longer refresh GPS `received_at` in the position cache. Previously, reusing cached coordinates on `#osmnote` reset age to 0 and bypassed `POS_MAX` / `POS_GOOD` validation.
- **Critical**: Immediate OSM success now sets `notified_sent=1`, preventing a duplicate Q→Note DM for the same note.
- Fixed `update_note_error` so retry counters are actually persisted in `last_error` (`intento n/N`), enabling failed-send notifications and stopping useless retry loops after max attempts.
- Fixed missing `locale` parameter in `send_note` method that prevented project attribution from being translated correctly.
- Fixed "Interface not connected, cannot send broadcast" warning during daily broadcast attempts by checking connection status before sending.
- Improved message reception reliability by subscribing to pubsub topics *before* creating the SerialInterface, ensuring all messages are captured.
- Added fallback subscription to general `meshtastic.receive` topic to catch packets that might not be published to specific topics.

### Changed
- Aligned README, architecture, API, and message-format docs with code (`POS_MAX=120s`, real Meshtastic protobuf stack, full command set).
- `#osmstatus` connectivity check targets OpenStreetMap instead of Google.
- **Logging Configuration**: Changed default log level from DEBUG to INFO for production use. Meshtastic library logging is now set to WARNING level to reduce verbosity.
- **Message Delays**: Increased delay between multi-part messages (e.g., `#osmhelp`) from 1 second to 2 seconds to prevent message loss in the mesh network. (Value at this release; see [Unreleased] for later increases.)
- **Documentation**: Updated `README.md` and help messages (`#osmhelp`, `#osmmorehelp`) to include `#osmnodes` command documentation.

### Technical Details
- Enhanced `MeshtasticSerial.start()` to subscribe to pubsub topics before connecting to ensure message capture.
- Added `_on_receive_all` method as a fallback handler for general `meshtastic.receive` topic, filtering by `portnum` and forwarding to appropriate handlers.
- Improved logging in `_on_receive_text` and `_on_receive_all` with INFO level messages for better debugging visibility.
- Added `is_connected()` method to `MeshtasticSerial` class for connection status checking.

## [0.1.1] - 2026-02-08

### Fixed
- **Critical**: Resolved `UnboundLocalError: cannot access local variable 'lat'` in `_handle_osmnote` method. The error occurred when GPS validation was enabled because `lat` and `lon` variables were only defined in certain code paths. Fixed by using `position.lat` and `position.lon` directly instead of intermediate variables.
- Fixed `MSG_ACK_SUCCESS() got an unexpected keyword argument 'locale'` error. Added `locale` parameter support to `MSG_ACK_SUCCESS` function to properly handle internationalization.
- Fixed "Data payload too big" errors when sending acknowledgment messages. Long confirmation messages are now automatically split into multiple parts using the existing `split_long_message` function, with appropriate delays between parts.

### Changed
- **User Experience**: Privacy warning message ("⚠️ No envíes datos personales ni emergencias de cualquier tipo") now appears only every 5 notes per user instead of in every message, reducing message repetition while still maintaining periodic reminders. The warning still appears in all error/rejection messages as they are less frequent.
- Modified `MSG_ACK_SUCCESS`, `MSG_ACK_QUEUED`, and `MSG_DUPLICATE` functions to accept an optional `show_warning` parameter (default: `True`) to control when the privacy warning is displayed.
- Updated `NotificationManager.send_ack` to calculate whether to show the warning based on the user's total note count (shows on notes 5, 10, 15, 20, etc.).

### Technical Details
- Improved error handling in `meshtastic_serial.py` with full traceback logging for better debugging.
- Enhanced message splitting logic to handle acknowledgment messages that exceed Meshtastic's payload size limits (233 bytes).
- Added anti-spam checks before sending multi-part acknowledgment messages to prevent notification flooding.

## [0.1.0] - 2026-02-03

### Added
- Initial MVP implementation
- Meshtastic USB serial communication with auto-reconnect
- GPS position caching and validation (POS_GOOD=15s, POS_MAX=60s)
- Command processing (#osmnote, #osmhelp, #osmstatus, #osmcount, #osmlist, #osmqueue)
- Deduplication logic (intra-node, 4 decimal precision, 120s time bucket)
- SQLite store-and-forward queue
- OSM Notes API integration with rate limiting (≥3s between sends)
- DM notification system with anti-spam (max 3/min/node)
- Systemd service configuration
- Comprehensive test suite with pytest
- Installation script for Raspberry Pi OS (`scripts/install_pi.sh`)
- Serial device detection script (`scripts/detect_serial.sh`)
- Documentation structure:
  - README.md (user-friendly, non-technical)
  - docs/spec.md (canonical specification)
  - docs/architecture.md (system architecture)
  - docs/message-format.md (Meshtastic message formats)
  - docs/API.md (internal API reference)
  - docs/SECURITY.md (security best practices)
  - docs/TROUBLESHOOTING.md (troubleshooting guide)
  - CONTRIBUTING.md (contribution guidelines)
- Project metadata files:
  - CHANGELOG.md (Keep a Changelog format)
  - CITATION.cff (citation metadata)
  - AUTHORS (authors and contributors)

### Security
- Non-root execution by default (User=nobody in systemd template)
- Auto-detection of service user in install script
- Security documentation and best practices

### Fixed
- Word boundary bug in `#osmnote` extraction (prevented false positives like `#osmnotetest`)
- Systemd service user configuration (auto-detection and fix script)
- Circular import in database module
- Test environment setup (permissions, mocking)

### Changed
- Moved documentation files to `docs/` directory for better organization
- Updated repository references to `https://github.com/OSM-Notes/osm-mesh-notes-gateway`
- Improved code documentation and docstrings
- Enhanced README.md for non-technical readers
- Added code formatting and linting tools (Black + Ruff)
- Established `pyproject.toml` as source of truth for dependencies

---

## Types of Changes

- **Added** for new features
- **Changed** for changes in existing functionality
- **Deprecated** for soon-to-be removed features
- **Removed** for now removed features
- **Fixed** for any bug fixes
- **Security** for vulnerability fixes
