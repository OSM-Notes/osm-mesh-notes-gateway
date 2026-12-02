# Agent guide — OSM Mesh Notes Gateway

Short contract for AI/human maintainers. **Do not duplicate** product rules here; follow [`docs/spec.md`](docs/spec.md) and [`src/gateway/config.py`](src/gateway/config.py).

## Source of truth

- Behavior: `docs/spec.md` + numeric constants in `src/gateway/config.py`.
- If code and spec diverge, **update both together**.
- Historical only (not current requirements): `CHANGELOG.md` `[0.1.0]`, `RELEASE_NOTES_v0.1.0.md`, and `docs/spec.md` §17.

## Closed decisions (do not “fix”)

- `POS_MAX = 120` (not 60); `POS_GOOD = 15`.
- Never refresh `position_cache.received_at` when a text message reuses cached lat/lon.
- Dedup: same `node_id` + normalized text + SQLite `ROUND(..., 4)` on lat/lon + 120 s time bucket. Use SQLite rounding (half away from zero), not Python `round()`.
- Transient OSM failures (timeout, connection, 429, 5xx) do **not** advance `OSM_MAX_RETRIES`; note stays `pending`.
- Exhausted permanent failures: status `failed` and `last_error` contains `(intento 3/3)`. Stop retrying until `#osmretry` from the owning node (or another intervention that clears the row). Transient failures stay `pending`.
- `DRY_RUN=true`: no real DMs, no OSM POSTs persisted as `sent`. `send_note()` may return a mock id when called directly; do not persist it.
- Anti-spam (3/min/node) applies only to Q→Note and exhausted-retry DMs. Replies to the command/ACK the user just sent always go out.
- Gateway Meshtastic role: `CLIENT_MUTE`. Field nodes: `CLIENT`.
- Default LoRa region: `ANZ` (Colombia and some others). Not “all LATAM”; not US default. Override with `LORA_REGION`.
- Transport: real Meshtastic protobuf via `meshtastic-python`. Not line-oriented text / 9600 console protocol.
- Arrival line: in-memory trail only, eight cardinals, pin stays on the reporter. No phone compass, no `ground_track`, no lat/lon offset. A short, slow, fast, or jumped segment leaves the line off and does not reject the note. The line is not part of dedup.
- Field position goes out on secondary channel `osmnotes` (public PSK `AQ==`, precision 32). Channel 0 stays the public preset so the frequency slot does not change. Empty or preset `FIELD_CHANNEL_NAME` fails startup. The gateway radio is not given that channel automatically.

## Module map

| Module | Role |
|--------|------|
| `commands.py` | Hashtags, GPS rules, dedupe trigger, i18n message templates |
| `database.py` | SQLite queue, claim/release (`pending`→`sending`→`sent`), prefs, position persistence |
| `osm_worker.py` | OSM Notes POST, rate limit, retry classification |
| `notifications.py` | DMs, split long messages, Q→Note, failure DMs, anti-spam |
| `meshtastic_serial.py` | USB serial, pubsub, `CLIENT_MUTE` / region, position packets |
| `position_cache.py` | In-memory + DB GPS age, arrival bearing from the trail |
| `main.py` | Orchestration, immediate send, worker loop, NTP correction |
| `field_usb.py` | Second USB radio: identify, GNSS check, optional field profile |
| `dashboard.py` | LAN HTML snapshot of the queue, plus the field-radio prompt |
| `mesh_bench.py` | Decisions for the hardware bench script. The running gateway does not import it |

## Do not expand without updating spec + ROADMAP

- Status `failed` is in `docs/spec.md` and `docs/ROADMAP.md`. Do not leave an exhausted row as `pending`.
- Do not persist DRY_RUN mock OSM ids.
- Out of scope for this product: Ushahidi, photos/multimedia, mobile phone gateway, global multi-gateway dedupe (see `docs/OUT_OF_SCOPE_MOBILE_GATEWAY.md`, `docs/DEDUP_API_EXTENSIONS.md`).

## Scripts

- Product scripts: install, health, mission report, export, backup (listed in `docs/README.md`).
- Lab/deploy-specific scripts (`sync_to_server.sh` default IP, bluetooth helpers, T-Echo channel checkers, `scripts/prueba_integracion.py`) are **not** the gateway contract. The bench procedure is spec §16.2.

## Verification

```bash
PYTHONPATH=src pytest tests/ -q
```

CI: `.github/workflows/ci.yml` (pytest on 3.8–3.11, Ruff, Black). There is no mypy job.

Chat / commits: user-facing discussion may be Spanish; **code comments and commit messages stay in English**.
