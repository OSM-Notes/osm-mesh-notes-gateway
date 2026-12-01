# Cómo verificar el canal en el T-Echo

La posición no sale por el canal público. El canal 0 sigue siendo el público
(nombre vacío o LongFast, clave `AQ==`) para no cambiar la frecuencia ni
perder los repetidores. La posición sale por un canal secundario `osmnotes`.

Firmware 2.7.26 (probado en un T-Echo, `2.7.26.54e0d8d`): si la posición sale
por un canal por defecto, al reiniciar `position_broadcast_secs` queda en
3600 s como mínimo (12 h si el rol es ROUTER) y el mínimo inteligente en
300 s. Un `#osmnote` se rechaza por GPS viejo.

## Desde la app Meshtastic

1. Conecta el teléfono al T-Echo (Bluetooth o USB).
2. Región LoRa: **ANZ** (Colombia; la misma del puesto).
3. Rol: **CLIENT**.
4. Canales → el canal principal sigue llamándose como el preset (vacío o LongFast). No lo renombres.
5. Canales → agregar → nombre `osmnotes` → clave `AQ==` (en la app sale como Default). Esa clave es pública; no es un secreto.
6. En `osmnotes`, activa la posición con ubicación precisa (precisión 32).
7. En el canal principal, apaga la posición (precisión 0).
8. Posición: broadcast 60 s, difusión inteligente 15 s / 100 m, actualización GPS 120 s.
9. Reinicia el radio y vuelve a leer esos dos intervalos. Tienen que seguir en **60** y **15**. Si ves **3600** y **300**, la posición sigue saliendo por el canal por defecto.

No hay un enlace de canal en la ayuda del puesto. Un enlace con `?add=true` existe en las apps recientes, pero un fallo de Android de principios de 2026 lo aplicaba como reemplazo del canal 0. Sin una prueba nueva en las dos tiendas, los pasos de arriba son el procedimiento.

## Desde el puesto (Heltec)

El servicio tiene el puerto. Para mirar:

```bash
sudo bash scripts/verificar_canal.sh
```

Para agregar `osmnotes` en el radio del puesto (no renombra el canal 0 ni el nodo):

```bash
sudo bash scripts/configurar_canal_gateway.sh
```

El proceso del gateway no escribe ese canal solo. Si falta, lo anota en el log como WARNING y lo muestra en el tablero de la LAN.

## Qué comparar

| | Canal 0 | osmnotes |
|---|---------|----------|
| Nombre | vacío o LongFast | `osmnotes` |
| Clave | `AQ==` (pública) | `AQ==` (pública) |
| Precisión de posición | 0 | 32 |
| Índice | 0 | el primer secundario libre (no tiene que ser el mismo número en todos los radios) |

El nombre del canal principal no se cambia: de él sale el slot de frecuencia. Un `#osmnote` puede seguir llegando por el canal público. La posición, no.
