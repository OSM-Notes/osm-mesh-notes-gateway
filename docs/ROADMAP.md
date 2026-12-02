# Roadmap

Prioridades para adopción humanitaria y extensiones técnicas.  
Alineado con [ADOPTION.md](ADOPTION.md) y la especificación [spec.md](spec.md).

Leyenda:
- **Must** — bloquea adopción seria sin el autor del software presente
- **Should** — alto valor, mismo producto (gateway fijo)
- **Later** — otro producto o dependencia externa

Los hashes de la columna Commit son de este repositorio. Un ítem Hecho cita el commit que lo dejó en ese estado. Un hash en un ítem Pendiente es trabajo parcial: no cierra la fila. Los ítems Should de esta tabla quedaron cerrados en `618a6e1`.

---

## Must (adopción)

| Ítem | Estado | Commit | Notas |
|------|--------|--------|--------|
| Spec canónica + docs alineadas al código | Hecho | `60bbd37` (archivo); alineación `15ced85`, `325136d` | `docs/spec.md`, architecture, message-format. Retoques posteriores en `8938e27` |
| Guía de adopción humanitaria | Hecho | `44e9d94` | `docs/ADOPTION.md` |
| Tarjeta de campo imprimible | Hecho | `44e9d94` | `docs/FIELD_CARD.md` |
| Script de salud operativa | Hecho | `44e9d94` | `scripts/health_check.sh` |
| Modo entrenamiento documentado (`DRY_RUN`) | Hecho (código ya existía) | `1affae6` (código); `44e9d94` (ADOPTION §4); aviso en `#osmstatus` en `15ced85` | ADOPTION §4 |
| Ética / do-no-harm operativa | Hecho (documento) | `44e9d94` | ADOPTION §5. No hay código asociado |
| Checklist de release versionado | Hecho (proceso) | `44e9d94` | El texto vive en § Release de este archivo. El tag de la versión desplegable es `v1.0.0`. Antes solo existía `v0.1.0`; `[0.2.0]` quedó en el changelog sin tag |
| Informe de misión + export CSV/JSON | Hecho | `15ced85` | `scripts/mission_report.sh`, `scripts/export_notes.sh` |
| Backup DB + timer diario opcional | Hecho | `15ced85` | `scripts/backup_db.sh`, `install_backup_timer.sh`, `systemd/lora-osmnotes-backup.*` |
| Guía PSK / canal dedicado por operación | Hecho (operativa) | `44e9d94` | ADOPTION §8. La PSK se configura en la app Meshtastic, no en este código |

---

## Should (mismo repo)

| Ítem | Valor humanitario | Estado | Commit | Notas |
|------|-------------------|--------|--------|--------|
| Plantillas de reporte (`#osmnote derrumbe`, etc.) | Menos errores de tipeo | Hecho | `618a6e1` | Seis atajos. El texto que no empieza por uno no cambia |
| Usar HDOP / precisión GPS en validación | Menos notas con cold-start malo | Hecho | `618a6e1` | `precision_bits`, HDOP o PDOP. Sin esos campos no hay rechazo. Umbral `GPS_PRECISION_MAX_METERS` (100). Con 16 bits (~730 m): un aviso en log, un DM y el `#osmnote` pide 32 bits en la app |
| Estado `failed` + reintento / visibilidad | Recuperar cola sin SSH | Hecho | `618a6e1` (base `f4fd3e0`, `b31fc17`) | Status `failed` al agotar intentos. `#osmretry` solo del nodo dueño. `#osmlist` usa ❌ |
| Dashboard HTML local read-only | Coordinación en puesto base | Hecho | `618a6e1` (lista) | `http://<ip>:8080/`. Lista, mapa de notas y rastro de 6 h en RAM (se pierde al reiniciar). Teselas locales si existe el PMTiles. Sin formularios. Cómo generar el mapa: `docs/manuals/admin.html` |
| OAuth OSM opcional | Notas atribuibles a org | Hecho | `618a6e1` | `OSM_OAUTH_TOKEN`. Vacío = POST anónimo |
| Export / informe de misión | Informes post-día | Hecho | `15ced85` | `mission_report` / `export_notes` |
| Backup DB + timer | Mitigar corrupción SD de la cola | Hecho | `15ced85` | |
| Enriquecer `#osmstatus` | Coordinación solo por mesh (sin SSH) | Hecho | `15ced85` | Día calendario de `TZ` afinado en `ef72d7e` |
| Más idiomas (`.po` + FIELD_CARD) | Operaciones fuera de es/en | Hecho (andamiaje) | `a848af0` (es/en); alta automática en `618a6e1` | Siguen solo `es` y `en`. Un `.po` nuevo basta para que `#osmlang` lo acepte. El test de catálogos está en `tests/test_i18n.py`. No se inventó un tercer idioma |
| Watchdog HW documentado | Despliegues solares largos | Hecho (documento) | `618a6e1` | ADOPTION, guía de terreno y `systemd/watchdog-drop-in.conf`. No se activa en `install_pi.sh`. No cubre un USB mudo |
| Recuperar radio USB muda | El puesto vuelve a oír sin SSH | Hecho | | Sonda local cada 60 s (`SERIAL_PROBE_INTERVAL`). Si no hay respuesta, el proceso sale. `ExecStopPost` resetea el USB de `SERIAL_PORT` y `Restart=always` arranca de nuevo. El silencio de la malla no cuenta. spec §5.1 |
| Configurar un segundo USB como reportero | No dejar el T-Echo a mano en la app | Hecho | | Ficha en el tablero. Identifica modelo y GNSS, pregunta, y escribe región, `CLIENT`, posición 60 s y el canal secundario `osmnotes` (precisión 32; canal 0 en 0). No toca el nombre ni los demás canales. Si el firmware revierte los intervalos, la ficha lo dice. El radio del puesto no se escribe desde la ficha: `scripts/configurar_canal_gateway.sh`. spec §5.2 |

---

## Later (ecosistema / otro producto)

| Ítem | Dónde |
|------|--------|
| Dedupe global entre gateways | [DEDUP_API_EXTENSIONS.md](DEDUP_API_EXTENSIONS.md) + OSM-Notes-API |
| Gateway móvil (teléfono store-and-forward) | [OUT_OF_SCOPE_MOBILE_GATEWAY.md](OUT_OF_SCOPE_MOBILE_GATEWAY.md) |
| Mapa/listado “notas desde mesh” | Capa web OSM-Notes |
| Allowlist de nodos / roles | Cuando el canal abierto no sea aceptable |
| Multimedia / fotos | Fuera del presupuesto útil de LoRa |
| Integración HOT Tasking Manager / uMap | Evitar diluir el MVP del gateway |

---

## Release checklist (cada versión estable)

Copiar a la descripción del release de GitHub:

```markdown
## Summary
- …

## Adoption
- [ ] Tag vX.Y.Z
- [ ] CHANGELOG [Unreleased] → versión fechada
- [ ] docs/spec.md revisada vs código
- [ ] CI verde
- [ ] install_pi.sh probado en Pi limpia (o nota de versión mínima de OS)
- [ ] FIELD_CARD y ADOPTION sin contradicciones
- [ ] Limitaciones conocidas listadas (GPS 120s, canal 0 público + osmnotes, anonimato OSM)

## Test plan
- [ ] #osmstatus / #osmnote online
- [ ] #osmnote offline → cola → envío al restaurar red
- [ ] Banco con radios (spec §16.2): `preflight` y `malla` en T-Echo + Pi con OSM de desarrollo
- [ ] Duplicado inmediato → ACK duplicate
- [ ] GPS stale (>120s) → rechazo
- [ ] DRY_RUN=true en taller (documentado)
- [ ] bash scripts/health_check.sh → exit 0 en setup sano
```

---

## Principio

> La siguiente versión “adoptable” no es más comandos mesh: es **kit de despliegue + confianza + operabilidad**.  
> Extensiones grandes (dedupe global, mobile gateway) solo cuando el gateway fijo se instala y opera sin el autor presente.
