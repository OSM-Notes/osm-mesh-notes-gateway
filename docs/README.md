# Índice de documentación

| Documento | Contenido |
|-----------|-----------|
| [spec.md](spec.md) | **Especificación canónica** (decisiones de producto/comportamiento) |
| [ADOPTION.md](ADOPTION.md) | **Adopción humanitaria** (despliegue, ética, operación, backups) |
| [ROADMAP.md](ROADMAP.md) | Prioridades Must / Should / Later + checklist de release |
| [FIELD_CARD.md](FIELD_CARD.md) | Tarjeta imprimible para reporteros (es/en) |
| [manuals/index.html](manuals/index.html) | **Manuales de uso sin internet** (admin de la Pi, terreno, guion de demo). Abrir el HTML en el navegador; no hace falta red |
| [architecture.md](architecture.md) | Componentes, flujos y threading |
| [message-format.md](message-format.md) | Protocolo Meshtastic (protobuf) y dict interno |
| [API.md](API.md) | Referencia de API interna Python |
| [EXAMPLES.md](EXAMPLES.md) | Ejemplos de uso en campo |
| [FIELD_DEPLOYMENT_GUIDE.md](FIELD_DEPLOYMENT_GUIDE.md) | Checklist de despliegue |
| [TROUBLESHOOTING.md](TROUBLESHOOTING.md) | Diagnóstico operativo |
| [SECURITY.md](SECURITY.md) | Seguridad operativa |
| [TIME_CONFIGURATION.md](TIME_CONFIGURATION.md) | Tiempo / NTP / corrección de timestamps |
| [DEDUP_API_EXTENSIONS.md](DEDUP_API_EXTENSIONS.md) | Futuro: dedupe entre gateways |
| [OUT_OF_SCOPE_MOBILE_GATEWAY.md](OUT_OF_SCOPE_MOBILE_GATEWAY.md) | Fuera de alcance: gateway móvil |

Guía de usuario e instalación: [`../README.md`](../README.md).

Scripts de producto (instalación y operación del gateway):
- [`../scripts/install_pi.sh`](../scripts/install_pi.sh) — instalación en Raspberry Pi
- [`../scripts/detect_serial.sh`](../scripts/detect_serial.sh) — detectar puerto USB Meshtastic
- [`../scripts/health_check.sh`](../scripts/health_check.sh) — salud
- [`../scripts/mission_report.sh`](../scripts/mission_report.sh) — informe de misión
- [`../scripts/export_notes.sh`](../scripts/export_notes.sh) — export CSV/JSON
- [`../scripts/backup_db.sh`](../scripts/backup_db.sh) — backup de la DB
- [`../scripts/install_backup_timer.sh`](../scripts/install_backup_timer.sh) — timer diario
- [`../scripts/configurar_canal_gateway.sh`](../scripts/configurar_canal_gateway.sh) — canal secundario `osmnotes` en el radio del puesto (no lo escribe el proceso)

Scripts de un despliegue concreto (no son el contrato del gateway; IP/host locales):
- [`../scripts/sync_to_server.sh`](../scripts/sync_to_server.sh) — sync con IP por defecto de lab
- [`../scripts/configurar_bluetooth.md`](../scripts/configurar_bluetooth.md) / `habilitar_bluetooth.sh` / `deshabilitar_bluetooth.sh`
- [`../scripts/verificar_techo_config.py`](../scripts/verificar_techo_config.py), `verificar_canal.sh`, `verificar_mesh.sh` y guías asociadas
- [`../scripts/prueba_integracion.py`](../scripts/prueba_integracion.py) — banco con T-Echo USB y la Pi (OSM de desarrollo). No entra en la CI. spec §16.2
