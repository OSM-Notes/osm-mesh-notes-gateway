"""Command processing and message templates."""

import logging
import re
import unicodedata
from datetime import datetime
from typing import Optional, Tuple, Union

from .config import (
    DEDUP_TIME_BUCKET_SECONDS,
    DEVICE_UPTIME_GPS_WAIT,
    DEVICE_UPTIME_RECENT,
    GPS_VALIDATION_DISABLED,
    MESHTASTIC_MAX_MESSAGE_LENGTH,
    POS_GOOD,
    POS_MAX,
    REPORTER_ALIAS_MAX_LEN,
)
from .database import Database
from .geocoding import GeocodingService
from .i18n import _, available_languages
from .position_cache import PositionCache, TravelApproach
from .rate_limiter import RateLimiter

logger = logging.getLogger(__name__)

_ALIAS_RE = re.compile(rf"^(?=.*[A-Za-z0-9])[A-Za-z0-9_-]{{1,{REPORTER_ALIAS_MAX_LEN}}}$")


def format_travel_approach(approach: TravelApproach, locale: Optional[str] = None) -> str:
    """Arrival sentence in the node's language. English uses N/SW/W/NW labels."""
    label = approach.cardinal
    lang = (locale or "es").split(".")[0].split("_")[0]
    if lang != "en":
        label = {"SW": "SO", "W": "O", "NW": "NO"}.get(approach.cardinal, approach.cardinal)
    return _("Llegó caminando hacia el {cardinal} (últimos ~{meters} m).", locale).format(
        cardinal=label, meters=approach.distance_m
    )


def _invalid_alias(locale: Optional[str]) -> str:
    return _(
        "❌ Nombre inválido. Usa hasta 16 caracteres: letras, números, _ o -. "
        "Ejemplo: #osmuser AngocA",
        locale,
    )


# Message template functions (translated)
def MSG_FALTA_TEXTO(locale: Optional[str] = None):
    return (
        _("❌ Falta el texto del reporte.\n", locale)
        + _("Usa: #osmnote <tu mensaje>\n", locale)
        + _("⚠️ No envíes datos personales ni emergencias de cualquier tipo.", locale)
    )


def MSG_ACK_SUCCESS(
    id: int, url: str, location: str = "", locale: Optional[str] = None, show_warning: bool = True
):
    message = (
        _("✅ Reporte recibido y nota creada en OSM.\n", locale)
        + _("📝 Nota: #{id}\n", locale).format(id=id)
        + f"{url}\n"
        + location
    )
    if show_warning:
        message += _("⚠️ No envíes datos personales ni emergencias de cualquier tipo.", locale)
    return message


def MSG_ACK_QUEUED(queue_id: str, locale: Optional[str] = None, show_warning: bool = True):
    message = _(
        "✅ Reporte recibido. Quedó en cola para enviar cuando haya Internet.\n", locale
    ) + _("📦 En cola: {queue_id}\n", locale).format(queue_id=queue_id)
    if show_warning:
        message += _("⚠️ No envíes datos personales ni emergencias de cualquier tipo.", locale)
    return message


def MSG_REJECT_NO_GPS(locale: Optional[str] = None):
    return (
        _("❌ Reporte recibido, pero no hay GPS reciente del dispositivo.\n", locale)
        + _("Mantén el T‑Echo encendido al aire libre 30–60 s y reenvía.\n", locale)
        + _("⚠️ No envíes datos personales ni emergencias de cualquier tipo.", locale)
    )


def MSG_REJECT_NO_GPS_RECENT_START(wait_time: Optional[int] = None, locale: Optional[str] = None):
    """Recent boot without usable GPS.

    ``wait_time`` is shown only while uptime is still under DEVICE_UPTIME_GPS_WAIT.
    After that, and until DEVICE_UPTIME_RECENT, ask to wait without a second count.
    """
    if wait_time is None:
        wait_line = _("Espera un poco más a que el GPS se estabilice y reenvía.\n", locale)
    else:
        wait_line = _(
            "Espera {wait_time} segundos más para que el GPS se estabilice y reenvía.\n", locale
        ).format(wait_time=wait_time)
    return (
        _("❌ El dispositivo se prendió hace poco, por lo que la posición no es precisa.\n", locale)
        + wait_line
        + _("⚠️ No envíes datos personales ni emergencias de cualquier tipo.", locale)
    )


def MSG_REJECT_INVALID_COORDS(locale: Optional[str] = None):
    return (
        _("❌ Las coordenadas GPS recibidas son inválidas.\n", locale)
        + _("Verifica que el GPS esté funcionando correctamente.\n", locale)
        + _("⚠️ No envíes datos personales ni emergencias de cualquier tipo.", locale)
    )


def MSG_REJECT_MESSAGE_TOO_LONG(max_len: int, locale: Optional[str] = None):
    return (
        _("❌ El mensaje es demasiado largo (máximo {max_len} caracteres).\n", locale).format(
            max_len=max_len
        )
        + _("Acorta el mensaje y reenvía.\n", locale)
        + _("⚠️ No envíes datos personales ni emergencias de cualquier tipo.", locale)
    )


def MSG_REJECT_STALE_GPS(locale: Optional[str] = None):
    return (
        _("❌ Reporte recibido, pero la última posición es muy vieja (>2 min).\n", locale)
        + _("Espera a que el GPS se actualice y reenvía.\n", locale)
        + _("⚠️ No envíes datos personales ni emergencias de cualquier tipo.", locale)
    )


def MSG_REJECT_STALE_GPS_DEFAULT_CHANNEL(locale: Optional[str] = None):
    """Stale fix that arrived on the public primary channel.

    On firmware 2.7 that channel cannot keep a 60 s broadcast: the radio
    raises it to at least an hour, so the note looks like old GPS.
    """
    return (
        _("❌ Reporte recibido, pero la última posición es muy vieja (>2 min).\n", locale)
        + _(
            "Llegó por el canal público. Falta el canal secundario osmnotes "
            "(clave AQ==, la Default pública): actívalo con posición precisa "
            "y apaga la posición del canal principal. Si no, el radio solo "
            "envía la posición cada hora.\n",
            locale,
        )
        + _("Espera a que el GPS se actualice y reenvía.\n", locale)
        + _("⚠️ No envíes datos personales ni emergencias de cualquier tipo.", locale)
    )


def MSG_SLOW_DEFAULT_CHANNEL(locale: Optional[str] = None):
    """One-time DM when positions on the public channel are slower than POS_MAX."""
    return _(
        "Tu posición sale por el canal público y tarda más de 2 min. "
        "Agrega el canal osmnotes (clave AQ==, la Default pública), "
        "activa ahí la posición precisa y apágala en el canal principal. "
        "Escribe #osmhelp.",
        locale,
    )


def osm_marker_url(lat: float, lon: float) -> str:
    """OSM link that drops a marker. Five decimals (~1 m) keep the DM short."""
    lat_s = f"{lat:.5f}"
    lon_s = f"{lon:.5f}"
    return "https://www.openstreetmap.org/" f"?mlat={lat_s}&mlon={lon_s}#map=18/{lat_s}/{lon_s}"


def format_position_heard_at(received_at: float) -> str:
    """Local clock time of a position packet, same style as #osmlist."""
    import pytz

    from .config import TZ

    tz = pytz.timezone(TZ)
    local = datetime.fromtimestamp(received_at, tz)
    tz_abbr = local.strftime("%Z") or TZ.split("/")[-1][:3].upper()
    return local.strftime("%Y-%m-%d %H:%M") + f" ({tz_abbr})"


def format_position_age(seconds: float, locale: Optional[str] = None) -> str:
    """How long ago a fix was heard. Under an hour, leftover seconds stay."""
    age_s = max(0, int(seconds))
    if age_s < 60:
        return _("{n}s", locale).format(n=age_s)
    if age_s < 3600:
        minutes, leftover = divmod(age_s, 60)
        if leftover:
            return _("{m} min {s}s", locale).format(m=minutes, s=leftover)
        return _("{n} min", locale).format(n=minutes)
    if age_s < 86400:
        return _("{n} h", locale).format(n=age_s // 3600)
    return _("{n} d", locale).format(n=age_s // 86400)


def MSG_STALE_GPS_LAST_FIX(
    received_at: float,
    age_seconds: float,
    lat: float,
    lon: float,
    locale: Optional[str] = None,
) -> str:
    """Second DM: when and where the last position packet was heard."""
    return (
        _("Última posición: {when}, hace {age}\n", locale).format(
            when=format_position_heard_at(received_at),
            age=format_position_age(age_seconds, locale),
        )
        + f"{lat:.5f}, {lon:.5f}\n"
        + osm_marker_url(lat, lon)
    )


def MSG_REJECT_POOR_PRECISION(meters: int, locale: Optional[str] = None):
    return _(
        "❌ La precisión del GPS es mala ({meters} m). Espera al aire libre y reenvía.\n",
        locale,
    ).format(meters=meters) + _(
        "⚠️ No envíes datos personales ni emergencias de cualquier tipo.", locale
    )


def MSG_POSITION_16BIT(locale: Optional[str] = None):
    """The radio's position setting is 16 bits. Waiting outdoors will not fix it."""
    return (
        _(
            "❌ Posición a 16 bits (~730 m). No marca un edificio.\n",
            locale,
        )
        + _(
            "App: Position → precisión GPS → 32 bits, antes de #osmnote.\n",
            locale,
        )
        + _("⚠️ No envíes datos personales ni emergencias de cualquier tipo.", locale)
    )


def MSG_DUPLICATE(locale: Optional[str] = None, show_warning: bool = True):
    message = _("✅ Reporte recibido (ya estaba registrado).\n", locale)
    if show_warning:
        message += _("⚠️ No envíes datos personales ni emergencias de cualquier tipo.", locale)
    return message


def MSG_FORGET(locale: Optional[str] = None):
    return _(
        "Olvidé este radio en el puesto. "
        "Borra el nodo del puesto en tu T-Echo y luego manda #osmstatus.",
        locale,
    )


def MSG_HELP(locale: Optional[str] = None):
    return (
        _("ℹ️ Comandos disponibles:\n\n", locale)
        + _("• #osmnote <mensaje> - Crear nota OSM\n", locale)
        + _(
            "• Atajos: derrumbe, via cerrada, puente danado, inundacion, escombros, punto de agua\n",
            locale,
        )
        + _(
            "• Si está a más de ~10 pasos, acércate o escribe distancia y lado (al N, 40 pasos).\n",
            locale,
        )
        + _("• #osmstatus - Ver estado del gateway\n", locale)
        + _("• #osmretry [Q-id] - Reintentar notas fallidas\n", locale)
        + _("• #osmforget - Olvidar la clave de este radio en el puesto\n", locale)
        + _("• #osmcount - Ver conteo de notas\n", locale)
        + _("• #osmlist [n] - Listar últimas notas\n", locale)
        + _("• #osmqueue - Ver tamaño de cola\n", locale)
        + _("• #osmnodes - Listar nodos en la red\n", locale)
        + _("• #osmhelp - Esta ayuda\n", locale)
        + _("• #osmmorehelp - Ayuda extendida con detalles\n\n", locale)
        + _("• #osmlang [es|en] - Cambiar idioma / Change language\n", locale)
        + _("• #osmuser [nombre] - Nombre corto del equipo en la nota\n\n", locale)
        + _("💡 Consejo: Configura #osmnote en Quick Chat.\n", locale)
        + _("Mensajes → menú (3 puntos) → Quick Chat → #osmnote\n", locale)
        + _("Desactiva 'Instantly send' para que quede 'Append to message'.\n\n", locale)
        + _("📱 Configuración recomendada para dispositivos móviles:\n", locale)
        + _(
            "Region: ANZ (Colombia default; not all LATAM — e.g. Brazil BR_902; set LORA_REGION) | Position Broadcast: 60s | Smart Broadcast: 15s/100m | GPS Update: 120s\n",
            locale,
        )
        + _(
            "Esos 60 s y 15 s solo se conservan si la posición sale por osmnotes. "
            "En el canal público el radio los sube a 1 hora al reiniciar.\n",
            locale,
        )
        + _(
            "Canal osmnotes (secundario; no reemplaces el principal): "
            "Canales → agregar → nombre osmnotes → clave AQ== (Default, pública). "
            "Activa la posición en osmnotes con ubicación precisa. "
            "Apaga la posición en el canal principal.\n",
            locale,
        )
        + _("Role: CLIENT (para reenviar mensajes #osmXXX)\n\n", locale)
        + _("⚠️ No envíes datos personales ni emergencias de cualquier tipo.", locale)
    )


def MSG_MORE_HELP(locale: Optional[str] = None):
    return (
        _("ℹ️ Información detallada:\n\n", locale)
        + _("📝 #osmnote <mensaje>\n", locale)
        + _("Crea una nota en OpenStreetMap con tu ubicación GPS.\n", locale)
        + _("El mensaje debe tener máximo 200 caracteres.\n", locale)
        + _("Requiere GPS activo y posición reciente (<2 min).\n", locale)
        + _("El pin es tu GPS. A unos 10 pasos basta con describir.\n", locale)
        + _(
            "Más lejos: acércate, o escribe distancia y lado "
            "(a 40 pasos al N, o a la derecha viniendo hacia el N).\n",
            locale,
        )
        + _(
            "Si el camino reciente es claro, la nota añade hacia dónde llegaste.\n",
            locale,
        )
        + _(
            "Atajo: #osmnote derrumbe [detalle] escribe una frase fija y conserva el resto.\n",
            locale,
        )
        + _(
            "Atajos: derrumbe, via cerrada, puente danado, inundacion, escombros, punto de agua.\n\n",
            locale,
        )
        + _("📊 #osmstatus\n", locale)
        + _("Muestra el estado del gateway:\n", locale)
        + _("• Si hay conexión a Internet\n", locale)
        + _("• Cola total y personal\n", locale)
        + _("• Notas enviadas/creadas hoy\n", locale)
        + _("• Edad del último envío exitoso\n", locale)
        + _("• Errores en cola, notas fallidas y aviso si DRY_RUN\n\n", locale)
        + _("🔁 #osmretry [Q-id]\n", locale)
        + _("Vuelve a encolar una nota tuya que OSM rechazó de forma definitiva.\n", locale)
        + _("Sin id, reintenta todas las tuyas. La de otro nodo se rechaza.\n\n", locale)
        + _("🔑 #osmforget\n", locale)
        + _(
            "Olvida la clave de este radio en el puesto. Solo después de flashear.\n",
            locale,
        )
        + _(
            "Borra también el nodo del puesto en tu T-Echo y luego manda #osmstatus.\n\n",
            locale,
        )
        + _("📈 #osmcount\n", locale)
        + _("Muestra cuántas notas has creado:\n", locale)
        + _("• Notas creadas hoy\n", locale)
        + _("• Total de notas creadas\n\n", locale)
        + _("📋 #osmlist [n]\n", locale)
        + _("Lista tus últimas notas creadas.\n", locale)
        + _("• Sin número: muestra las últimas 5\n", locale)
        + _("• Con número: muestra las últimas n (máximo 20)\n", locale)
        + _("• Ejemplo: #osmlist 10\n", locale)
        + _("• Muestra notas pendientes y enviadas\n\n", locale)
        + _("📦 #osmqueue\n", locale)
        + _("Muestra el tamaño de las colas:\n", locale)
        + _("• Cola total del gateway\n", locale)
        + _("• Tu cola personal\n\n", locale)
        + _("📡 #osmnodes\n", locale)
        + _("Lista todos los nodos conocidos en la red mesh.\n", locale)
        + _("Muestra:\n", locale)
        + _("• Node ID de cada dispositivo\n", locale)
        + _("• Última posición GPS conocida\n", locale)
        + _("• Tiempo desde la última vez visto\n", locale)
        + _("• Número de veces que se ha visto\n\n", locale)
        + _("Útil para validar conectividad entre dispositivos.\n\n", locale)
        + _("🌐 #osmlang [es|en]\n", locale)
        + _("Cambia el idioma de los mensajes.\n", locale)
        + _("• Sin parámetro: muestra idioma actual\n", locale)
        + _("• Con parámetro: cambia idioma (es=Español, en=English)\n\n", locale)
        + _("👤 #osmuser [nombre]\n", locale)
        + _("Nombre corto (máximo 16) que se añade a tus notas OSM.\n", locale)
        + _("No es tu usuario de OpenStreetMap. Es opcional.\n", locale)
        + _("• Sin parámetro: muestra el nombre actual\n", locale)
        + _("• #osmuser - lo borra\n", locale)
        + _("• Ejemplo: #osmuser AngocA\n", locale)
        + _("Al fijarlo, el puesto avisa que saldrá en la nota pública.\n\n", locale)
        + _("💡 Quick Chat (para facilitar #osmnote desde la app):\n", locale)
        + _("1. Abre la pantalla de mensajes (Conversations)\n", locale)
        + _("2. Toca el menú (3 puntos) arriba a la derecha\n", locale)
        + _("3. Selecciona 'Quick Chat'\n", locale)
        + _("4. Agrega: #osmnote\n", locale)
        + _("5. Desactiva 'Instantly send' para que quede 'Append to message'\n", locale)
        + _("6. Luego selecciona #osmnote y escribe tu reporte\n\n", locale)
        + _("Esto evita errores al escribir el hashtag.\n\n", locale)
        + _("📡 Configuración de Role (para reenvío de mensajes):\n", locale)
        + _("Para que los mensajes #osmXXX lleguen al gateway:\n", locale)
        + _("• Dispositivos móviles: Role = CLIENT\n", locale)
        + _("• Esto permite que el dispositivo reenvíe mensajes\n", locale)
        + _("• Configuración: Settings → Device → Role → CLIENT\n", locale)
        + _("• Nota: CLIENT_MUTE no reenvía mensajes\n\n", locale)
        + _("📡 Canal de la posición:\n", locale)
        + _(
            "El canal principal sigue siendo el público (LongFast). "
            "La posición sale por un canal secundario llamado osmnotes.\n",
            locale,
        )
        + _(
            "En la app: Canales → agregar → nombre osmnotes → clave AQ== "
            "(la Default pública, no es secreta).\n",
            locale,
        )
        + _(
            "Activa la posición en osmnotes con ubicación precisa (32 bits) "
            "y apágala en el canal principal.\n",
            locale,
        )
        + _(
            "Si no, al reiniciar el radio la posición pasa a 1 hora y el puesto "
            "rechaza la nota por GPS viejo.\n\n",
            locale,
        )
        + _("⚠️ No envíes datos personales ni emergencias de cualquier tipo.", locale)
    )


def MSG_Q_TO_NOTE(queue_id: str, note_id: int, url: str, locale: Optional[str] = None):
    return (
        _("✅ Enviado desde cola: {queue_id} → Nota OSM #{note_id}\n", locale).format(
            queue_id=queue_id, note_id=note_id
        )
        + url
    )


def MSG_DAILY_BROADCAST(locale: Optional[str] = None):
    """Short public-channel announcement. Nearby nodes learn the gateway is on."""
    return _("Puesto de notas OSM activo: escribe #osmhelp", locale)


def _fold_accents(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", text)
    stripped = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return stripped.casefold()


# Longer phrases first. Each keyword is matched on whole words at the start.
_REPORT_TEMPLATE_DEFS = (
    (("punto de agua", "water point"), "Punto de agua."),
    (("via cerrada", "road closed"), "Vía cerrada. No hay paso."),
    (("puente danado", "damaged bridge"), "Puente dañado."),
    (("inundacion", "flood"), "Inundación. Zona con agua sobre la vía."),
    (("escombros", "debris", "rubble"), "Escombros en la vía."),
    (("derrumbe", "landslide"), "Derrumbe. Paso bloqueado o estructura caída."),
)


def expand_report_template(text: str, locale: Optional[str] = None) -> str:
    """Replace a leading field shortcut with its canonical sentence.

    Unknown text is returned unchanged. Extra words after the shortcut are kept.
    The sentence follows the node's language.
    """
    raw = text.strip()
    words = raw.split()
    if not words:
        return raw
    folded_words = [_fold_accents(word) for word in words]
    for keywords, msgid in _REPORT_TEMPLATE_DEFS:
        for keyword in keywords:
            key_words = _fold_accents(keyword).split()
            size = len(key_words)
            if folded_words[:size] != key_words:
                continue
            extra = " ".join(words[size:])
            phrase = _(msgid, locale)
            if extra:
                return f"{phrase} {extra}"
            return phrase
    return raw


class CommandProcessor:
    """Process Meshtastic commands and messages."""

    # Hashtag variants for osmnote
    OSMNOTE_VARIANTS = [
        r"#osmnote\b",
        r"#osmnotes\b",  # Plural variant (common typo)
        r"#osm-note\b",
        r"#osm-notes\b",  # Plural variant with hyphen
        r"#osm_note\b",
        r"#osm_notes\b",  # Plural variant with underscore
    ]

    def __init__(self, db: Database, position_cache: PositionCache):
        self.db = db
        self.position_cache = position_cache
        self.rate_limiter = RateLimiter()
        self.geocoding = GeocodingService()
        # Set from the gateway radio at connect. A private primary channel is
        # not described as the public channel.
        self.primary_channel_is_default = False

    def normalize_text(self, text: str) -> str:
        """Normalize text for deduplication."""
        # Trim and collapse whitespace
        text = " ".join(text.strip().split())
        return text

    def extract_osmnote(self, text: str) -> Optional[str]:
        """
        Extract osmnote command and return remaining text.

        Uses regex with word boundaries to ensure the hashtag is a complete word,
        preventing false matches like '#osmnotetest' from being treated as '#osmnote'.

        Args:
            text: Input text that may contain #osmnote command

        Returns:
            Remaining text after removing the hashtag, or None if no valid match found
        """
        for variant in self.OSMNOTE_VARIANTS:
            # Use regex search to check for match with word boundaries
            match = re.search(variant, text, flags=re.IGNORECASE)
            if match:
                # Remove the hashtag and return remaining text
                remaining = re.sub(
                    variant,
                    "",
                    text,
                    flags=re.IGNORECASE,
                ).strip()
                return remaining
        return None

    def process_message(
        self,
        node_id: str,
        text: str,
        lat: Optional[float] = None,
        lon: Optional[float] = None,
        timestamp: Optional[float] = None,
        device_uptime: Optional[float] = None,
        position_source: str = "none",
    ) -> Tuple[str, Optional[Union[str, Tuple[str, ...]]]]:
        """
        Process incoming message and return command type and response.

        Updates position cache if GPS data is provided (and not from node_info).
        Processes commands and creates notes for #osmnote reports.

        Args:
            node_id: Meshtastic node ID sending the message
            text: Message text content
            lat: Optional latitude (for note creation / node_info fallback only;
                does not refresh cache age)
            lon: Optional longitude (same as lat)
            timestamp: Optional message timestamp (defaults to current time)
            device_uptime: Optional seconds since device boot
            position_source: "cache" | "node_info" | "none" - do not treat node_info as fresh

        Returns:
            Tuple of (command_type, response_message):
            - command_type: One of 'osmnote', 'osmnote_queued', 'osmnote_reject',
              'osmnote_duplicate', 'osmhelp', 'osmmorehelp', 'osmstatus', 'osmcount', 'osmlist',
              'osmqueue', 'ignore'
            - response_message: Response text for commands, queue_id for osmnote_queued,
              a pair of DM texts for a stale-GPS rejection, or None for ignored messages

        Examples:
            >>> processor.process_message("node1", "#osmhelp")
            ('osmhelp', 'ℹ️ Para crear una nota...')

            >>> processor.process_message("node1", "#osmmorehelp")
            ('osmmorehelp', 'ℹ️ Información adicional...')

            >>> processor.process_message("node1", "#osmnote test", lat=1.0, lon=2.0)
            ('osmnote_queued', 'Q-0001')
        """
        if not text or not text.strip():
            return "ignore", None

        text = text.strip()
        text_lower = text.lower()

        # Do NOT update position cache from text messages. Cached lat/lon are
        # already stored when POSITION packets arrive. Updating here would reset
        # received_at and make stale GPS look fresh (bypassing POS_MAX).

        # Get user's preferred language
        user_lang = self.db.get_user_language(node_id)

        # Check for commands
        if text_lower == "#osmhelp":
            return "osmhelp", MSG_HELP(user_lang)

        if text_lower == "#osmmorehelp":
            return "osmmorehelp", MSG_MORE_HELP(user_lang)

        if text_lower.startswith("#osmlang"):
            return self._handle_lang(node_id, text, user_lang)

        if text_lower == "#osmuser" or text_lower.startswith("#osmuser "):
            return self._handle_user(node_id, text, user_lang)

        if text_lower == "#osmstatus":
            return self._handle_status(node_id, user_lang)

        if text_lower == "#osmforget":
            return "osmforget", MSG_FORGET(user_lang)

        if text_lower.startswith("#osmcount"):
            _, count_msg = self._handle_count(node_id, user_lang)
            return "osmcount", count_msg

        if text_lower.startswith("#osmlist"):
            return self._handle_list(node_id, text, user_lang)

        if text_lower == "#osmqueue":
            _, queue_msg = self._handle_queue(node_id, user_lang)
            return "osmqueue", queue_msg

        if text_lower == "#osmnodes":
            return self._handle_nodes(user_lang)

        if text_lower == "#osmretry" or text_lower.startswith("#osmretry "):
            return self._handle_retry(node_id, text, user_lang)

        # Check for osmnote
        osmnote_text = self.extract_osmnote(text)
        if osmnote_text is not None:
            return self._handle_osmnote(
                node_id,
                osmnote_text,
                timestamp,
                device_uptime,
                user_lang,
                msg_lat=lat,
                msg_lon=lon,
                position_source=position_source,
            )

        # Ignore other messages
        return "ignore", None

    def _handle_status(self, node_id: str, locale: Optional[str] = None) -> Tuple[str, str]:
        """Handle #osmstatus command (rich mesh-facing operational snapshot)."""
        import time as time_mod

        import pytz
        import requests

        from .config import DRY_RUN, TZ

        internet_ok = False
        try:
            # Prefer OSM itself as connectivity check (same dependency as note upload)
            response = requests.get("https://www.openstreetmap.org", timeout=3)
            internet_ok = response.status_code == 200
        except requests.RequestException:
            pass

        gw = self.db.get_gateway_status_stats(timezone=TZ)
        node_stats = self.db.get_node_stats(node_id, timezone=TZ)
        node_queue = node_stats["queue"]

        # Relative age of last successful send
        last_sent_line = _("Último envío: nunca", locale)
        last_sent_at = gw.get("last_sent_at")
        if last_sent_at:
            try:
                sent_str = str(last_sent_at)
                if "Z" in sent_str or "+" in sent_str:
                    sent_dt = datetime.fromisoformat(sent_str.replace("Z", "+00:00"))
                else:
                    sent_dt = datetime.fromisoformat(sent_str)
                    if sent_dt.tzinfo is None:
                        sent_dt = pytz.UTC.localize(sent_dt)
                age_s = max(0, int(time_mod.time() - sent_dt.timestamp()))
                if age_s < 60:
                    age_txt = _("{n}s", locale).format(n=age_s)
                elif age_s < 3600:
                    age_txt = _("{n} min", locale).format(n=age_s // 60)
                elif age_s < 86400:
                    age_txt = _("{n} h", locale).format(n=age_s // 3600)
                else:
                    age_txt = _("{n} d", locale).format(n=age_s // 86400)
                note_id = gw.get("last_osm_note_id")
                if note_id:
                    last_sent_line = _("Último envío: hace {age} (#{id})", locale).format(
                        age=age_txt, id=note_id
                    )
                else:
                    last_sent_line = _("Último envío: hace {age}", locale).format(age=age_txt)
            except (ValueError, TypeError, OSError):
                last_sent_line = _("Último envío: desconocido", locale)

        status_msg = (
            _("ℹ️ Gateway activo\n", locale)
            + _("Internet: {status}\n", locale).format(status="✅ OK" if internet_ok else "❌ NO")
            + _("Cola: {total} (tuyas: {mine})\n", locale).format(
                total=gw["pending"], mine=node_queue
            )
            + _("Hoy: {sent} enviadas / {created} nuevas\n", locale).format(
                sent=gw["sent_today"], created=gw["created_today"]
            )
            + f"{last_sent_line}\n"
            + _("Errores en cola: {n}\n", locale).format(n=gw["pending_errors"])
            + _("Fallidas: {n}", locale).format(n=gw.get("failed", 0))
        )
        if DRY_RUN:
            status_msg += "\n" + _("⚠️ DRY_RUN (no sube a OSM)", locale)
        return "osmstatus", status_msg

    def _handle_count(self, node_id: str, locale: str) -> Tuple[str, str]:
        """Handle #osmcount command."""
        from .config import TZ

        stats = self.db.get_node_stats(node_id, timezone=TZ)
        count_msg = (
            _("📊 Notas creadas:\n", locale)
            + _("Hoy: {today}\n", locale).format(today=stats["today"])
            + _("Total: {total}", locale).format(total=stats["total"])
        )
        return "osmcount", count_msg

    def _handle_list(
        self, node_id: str, text: str, locale: Optional[str] = None
    ) -> Tuple[str, str]:
        """Handle #osmlist [n] command."""
        # Extract number
        parts = text.split()
        limit = 5
        if len(parts) > 1:
            try:
                limit = int(parts[1])
                limit = min(max(limit, 1), 20)  # Clamp between 1 and 20
            except ValueError:
                pass

        notes = self.db.get_node_notes(node_id, limit=limit, include_pending=True)
        if not notes:
            return "osmlist", _("📝 No hay notas registradas.", locale)

        # Convert UTC timestamps to server timezone for display
        import pytz

        from .config import TZ

        tz = pytz.timezone(TZ)

        lines = [_("📝 Últimas {count} notas:", locale).format(count=len(notes))]
        for note in notes:
            if note["status"] == "failed":
                status_icon = "❌"
            elif note["status"] in ("pending", "sending"):
                status_icon = "⏳"
            else:
                status_icon = "✅"
            # Parse UTC datetime and convert to server timezone
            created_str = note["created_at"]
            try:
                # Parse as UTC (stored as UTC in database)
                if "Z" in created_str or "+" in created_str or created_str.endswith("UTC"):
                    created_utc = datetime.fromisoformat(created_str.replace("Z", "+00:00"))
                else:
                    # No timezone info, assume UTC
                    created_utc = datetime.fromisoformat(created_str)
                    created_utc = pytz.UTC.localize(created_utc)
                # Convert to server timezone
                created_local = created_utc.astimezone(tz)
                # Format with timezone abbreviation
                tz_abbr = created_local.strftime("%Z") or TZ.split("/")[-1][:3].upper()
                created = created_local.strftime(f"%Y-%m-%d %H:%M ({tz_abbr})")
            except (ValueError, AttributeError):
                # Fallback to original format if parsing fails
                created = datetime.fromisoformat(created_str).strftime("%Y-%m-%d %H:%M")
            text_preview = (
                note["text_original"][:30] + "..."
                if len(note["text_original"]) > 30
                else note["text_original"]
            )
            if note["status"] == "sent" and note["osm_note_url"]:
                lines.append(f"{status_icon} {created}: {text_preview} → {note['osm_note_url']}")
            else:
                lines.append(f"{status_icon} {created}: {text_preview} [{note['local_queue_id']}]")

        return "osmlist", "\n".join(lines)

    def _handle_queue(self, node_id: str, locale: str) -> Tuple[str, str]:
        """Handle #osmqueue command."""
        total_queue = self.db.get_total_queue_size()
        node_stats = self.db.get_node_stats(node_id)
        node_queue = node_stats["queue"]

        queue_msg = (
            _("📦 Cola:\n", locale)
            + _("Total: {total}\n", locale).format(total=total_queue)
            + _("Tu cola: {queue}", locale).format(queue=node_queue)
        )
        return "osmqueue", queue_msg

    def _handle_retry(
        self, node_id: str, text: str, locale: Optional[str] = None
    ) -> Tuple[str, str]:
        """Requeue failed notes owned by this node. Other nodes are rejected."""
        parts = text.split()
        if len(parts) == 1:
            requeued = self.db.requeue_failed_notes_for_node(node_id)
            if not requeued:
                return "osmretry", _("❌ No hay notas fallidas para reintentar.", locale)
            ids = ", ".join(requeued)
            return "osmretry", _("✅ Reintento pedido: {ids}", locale).format(ids=ids)

        queue_id = parts[1].upper()
        if not queue_id.startswith("Q-"):
            queue_id = f"Q-{queue_id}"
        outcome = self.db.requeue_failed_note(queue_id, node_id)
        if outcome == "ok":
            return "osmretry", _("✅ Reintento pedido: {ids}", locale).format(ids=queue_id)
        if outcome == "not_owner":
            return "osmretry", _("❌ {qid} no es una nota tuya.", locale).format(qid=queue_id)
        return "osmretry", _("❌ {qid} no es una nota fallida tuya.", locale).format(qid=queue_id)

    def _handle_nodes(self, locale: Optional[str] = None) -> Tuple[str, str]:
        """Handle #osmnodes command - list all known nodes in the mesh."""
        import time

        # Get all positions from database
        all_positions = self.db.load_all_positions()

        if not all_positions:
            return "osmnodes", _(
                "📡 No hay nodos conocidos en la red\nNo known nodes in the mesh", locale
            )

        # Sort by last seen (most recent first)
        nodes_list = []
        now = time.time()

        for node_id, pos_data in all_positions.items():
            received_at = pos_data.get("received_at", 0)
            age_seconds = now - received_at

            # Format age
            if age_seconds < 60:
                age_str = _("{sec}s", locale).format(sec=int(age_seconds))
            elif age_seconds < 3600:
                age_str = _("{min}m", locale).format(min=int(age_seconds / 60))
            elif age_seconds < 86400:
                age_str = _("{hr}h", locale).format(hr=int(age_seconds / 3600))
            else:
                age_str = _("{days}d", locale).format(days=int(age_seconds / 86400))

            lat = pos_data.get("lat")
            lon = pos_data.get("lon")
            seen_count = pos_data.get("seen_count", 1)

            nodes_list.append(
                {
                    "node_id": node_id,
                    "lat": lat,
                    "lon": lon,
                    "age": age_seconds,
                    "age_str": age_str,
                    "seen_count": seen_count,
                }
            )

        # Sort by most recent first
        nodes_list.sort(key=lambda x: x["age"])

        # Build response message
        header = _("📡 Nodos en la red ({count}):\n", locale).format(count=len(nodes_list))
        nodes_msg = []

        for i, node in enumerate(nodes_list[:20], 1):  # Limit to 20 nodes
            node_line = f"{i}. {node['node_id']}"
            if node["lat"] and node["lon"]:
                node_line += f" ({node['lat']:.4f}, {node['lon']:.4f})"
            node_line += f" - {_('visto hace', locale)} {node['age_str']}"
            if node["seen_count"] > 1:
                node_line += f" ({node['seen_count']}x)"
            nodes_msg.append(node_line)

        if len(nodes_list) > 20:
            nodes_msg.append(_("\n... y {more} más", locale).format(more=len(nodes_list) - 20))

        return "osmnodes", header + "\n".join(nodes_msg)

    def _validate_coordinates(
        self, lat: float, lon: float, locale: Optional[str] = None
    ) -> Tuple[bool, Optional[str]]:
        """
        Validate GPS coordinates.

        Args:
            lat: Latitude to validate
            lon: Longitude to validate
            locale: Optional locale for error messages

        Returns:
            Tuple of (is_valid, error_message)
        """
        # Check for invalid coordinates (0,0 is often a default/error value)
        if lat == 0.0 and lon == 0.0:
            return False, MSG_REJECT_INVALID_COORDS(locale=locale)

        # Check valid ranges
        if not (-90 <= lat <= 90):
            return False, MSG_REJECT_INVALID_COORDS(locale=locale)

        if not (-180 <= lon <= 180):
            return False, MSG_REJECT_INVALID_COORDS(locale=locale)

        return True, None

    def _handle_lang(
        self, node_id: str, text: str, locale: Optional[str] = None
    ) -> Tuple[str, str]:
        """Handle #osmlang command."""
        parts = text.split()

        # If no language specified, show current language
        if len(parts) == 1:
            current_lang = self.db.get_user_language(node_id)
            lang_display = {"es": "Español", "en": "English"}.get(current_lang, current_lang)
            return "osmlang", _("🌐 Idioma actual / Current language: {lang}", locale).format(
                lang=lang_display
            )

        # Parse language parameter
        if len(parts) >= 2:
            new_lang = parts[1].lower().strip()
            allowed = available_languages()

            # Validate language
            if new_lang not in allowed:
                codes = " ".join(f"#osmlang {code}" for code in sorted(allowed))
                return "osmlang", _("❌ Idioma inválido. Opciones: {codes}", locale).format(
                    codes=codes
                )

            # Change language
            try:
                self.db.set_user_language(node_id, new_lang)
                lang_display = {"es": "Español", "en": "English"}.get(new_lang, new_lang)
                # Use the new language for the response
                return "osmlang", _(
                    "✅ Idioma cambiado a {lang} / Language changed to {lang}", new_lang
                ).format(lang=lang_display)
            except Exception as e:
                logger.error(f"Error changing language for {node_id}: {e}")
                return "osmlang", _("❌ Error al cambiar idioma / Error changing language", locale)

        # Fallback
        current_lang = self.db.get_user_language(node_id)
        lang_display = {"es": "Español", "en": "English"}.get(current_lang, current_lang)
        return "osmlang", _("🌐 Idioma actual / Current language: {lang}", locale).format(
            lang=lang_display
        )

    def _handle_user(
        self, node_id: str, text: str, locale: Optional[str] = None
    ) -> Tuple[str, str]:
        """Handle #osmuser. The label is optional and is copied onto later notes."""
        parts = text.split()
        if len(parts) == 1:
            current = self.db.get_reporter_alias(node_id)
            if current:
                return "osmuser", _("ℹ️ Equipo actual: {alias}", locale).format(alias=current)
            return "osmuser", _(
                "ℹ️ Sin equipo. Envía #osmuser Nombre "
                "(máx. 16: letras, números, _ o -). Si lo fijas, saldrá en la nota pública.",
                locale,
            )

        if len(parts) != 2:
            return "osmuser", _invalid_alias(locale)
        token = parts[1]
        if token == "-":
            self.db.set_reporter_alias(node_id, None)
            return "osmuser", _("✅ Equipo borrado. Las notas nuevas no llevarán nombre.", locale)
        if not _ALIAS_RE.fullmatch(token):
            return "osmuser", _invalid_alias(locale)

        alias = token
        self.db.set_reporter_alias(node_id, alias)
        return "osmuser", _(
            "✅ Equipo: {alias}\n"
            "Ese nombre se añadirá a las notas de OpenStreetMap. Son públicas y permanecen.",
            locale,
        ).format(alias=alias)

    def _reject_recent_start(
        self, device_uptime: Optional[float], locale: Optional[str]
    ) -> Optional[Tuple[str, str]]:
        """Recent-boot rejection when there is no usable GPS, or None."""
        if device_uptime is None or device_uptime >= DEVICE_UPTIME_RECENT:
            return None
        if device_uptime < DEVICE_UPTIME_GPS_WAIT:
            wait_time = max(1, int(DEVICE_UPTIME_GPS_WAIT - device_uptime))
            return "osmnote_reject", MSG_REJECT_NO_GPS_RECENT_START(
                wait_time=wait_time, locale=locale
            )
        return "osmnote_reject", MSG_REJECT_NO_GPS_RECENT_START(locale=locale)

    def _handle_osmnote(
        self,
        node_id: str,
        text: str,
        timestamp: Optional[float],
        device_uptime: Optional[float] = None,
        locale: Optional[str] = None,
        msg_lat: Optional[float] = None,
        msg_lon: Optional[float] = None,
        position_source: str = "none",
    ) -> Tuple[str, Optional[Union[str, Tuple[str, ...]]]]:
        """Handle #osmnote command."""
        import time

        from .position_cache import Position

        # Check if text is empty (only hashtag) before expanding a shortcut.
        if not text or not text.strip():
            return "osmnote_reject", MSG_FALTA_TEXTO(locale)

        text = expand_report_template(text, locale)

        # Check message length on the text that will be stored and sent.
        if len(text) > MESHTASTIC_MAX_MESSAGE_LENGTH:
            return "osmnote_reject", MSG_REJECT_MESSAGE_TOO_LONG(
                max_len=MESHTASTIC_MAX_MESSAGE_LENGTH, locale=locale
            )

        text_normalized = self.normalize_text(text)

        # Position from message (node_info) when gateway has no recent position packet from this node.
        # node_info can be old, so we use it but always mark as approximate and do not update cache.
        use_message_position = (
            position_source == "node_info" and msg_lat is not None and msg_lon is not None
        )

        if use_message_position:
            position = Position(lat=msg_lat, lon=msg_lon, received_at=time.time(), seen_count=1)
            logger.info(
                f"Using position from node_info for {node_id}: ({position.lat}, {position.lon}) "
                "- marked as approximate (node_info may be old)"
            )
        else:
            # Get position from cache (from real POSITION_APP packets)
            position = self.position_cache.get(node_id)
            logger.debug(f"Position cache lookup for {node_id}: {position}")

            if position:
                pos_age = self.position_cache.get_age(node_id)
                logger.debug(
                    f"Position found in cache for {node_id}: lat={position.lat}, lon={position.lon}, "
                    f"age={pos_age}s, source={position_source}"
                )
            else:
                logger.warning(f"No position found in cache for {node_id}")

        # If GPS validation is disabled, use a default position (Bogotá center)
        if GPS_VALIDATION_DISABLED:
            if not position:
                # Use default position for Bogotá if no GPS available
                default_lat = 4.6097
                default_lon = -74.0817
                logger.warning(
                    f"GPS validation disabled - using default position for {node_id}: ({default_lat}, {default_lon})"
                )
                position = Position(
                    lat=default_lat, lon=default_lon, received_at=time.time(), seen_count=1
                )
            # Skip GPS validation checks
        else:
            # Normal GPS validation flow (when not using message position from node_info)
            if not position:
                recent = self._reject_recent_start(device_uptime, locale)
                if recent:
                    return recent
                return "osmnote_reject", MSG_REJECT_NO_GPS(locale=locale)

            # Validate coordinates
            is_valid, error_msg = self._validate_coordinates(
                position.lat, position.lon, locale=locale
            )
            if not is_valid:
                return "osmnote_reject", error_msg

            if not use_message_position:
                # Check position age (only when using cache - we already trust node_info for this note)
                pos_age = self.position_cache.get_age(node_id)
                if pos_age is None or pos_age > POS_MAX:
                    recent = self._reject_recent_start(device_uptime, locale)
                    if recent:
                        return recent
                    on_default_channel = self.primary_channel_is_default and (
                        getattr(position, "channel", None) == 0
                    )
                    if on_default_channel:
                        reject = MSG_REJECT_STALE_GPS_DEFAULT_CHANNEL(locale=locale)
                    else:
                        reject = MSG_REJECT_STALE_GPS(locale=locale)
                    if position is not None and pos_age is not None:
                        where = MSG_STALE_GPS_LAST_FIX(
                            position.received_at,
                            pos_age,
                            position.lat,
                            position.lon,
                            locale=locale,
                        )
                        return "osmnote_reject", (reject, where)
                    return "osmnote_reject", reject

            from .config import (
                GPS_PRECISION_CHECK,
                GPS_PRECISION_MAX_METERS,
                POSITION_BITS_ALERT,
            )

            precision_m = getattr(position, "precision_m", None)
            precision_bits = getattr(position, "precision_bits", None)
            if GPS_PRECISION_CHECK and precision_bits == POSITION_BITS_ALERT:
                return "osmnote_reject", MSG_POSITION_16BIT(locale=locale)
            if (
                GPS_PRECISION_CHECK
                and precision_m is not None
                and precision_m > GPS_PRECISION_MAX_METERS
            ):
                return "osmnote_reject", MSG_REJECT_POOR_PRECISION(
                    meters=int(round(precision_m)), locale=locale
                )

        # Determine if position is approximate
        is_approximate = use_message_position
        if not is_approximate and not GPS_VALIDATION_DISABLED:
            pos_age = self.position_cache.get_age(node_id)
            if pos_age is not None:
                is_approximate = POS_GOOD < pos_age <= POS_MAX

        if is_approximate:
            text_normalized = f"[posición aproximada] {text_normalized}"

        # The arrival line is derived from the trail. It is not part of the
        # user's text, so a later retry still matches the same report.
        approach = self.position_cache.travel_approach(node_id, position.lat, position.lon)
        approach_text = format_travel_approach(approach, locale) if approach else None

        # Check for duplicates
        recv_time = timestamp or time.time()
        time_bucket = int(recv_time / DEDUP_TIME_BUCKET_SECONDS)

        if self.db.check_duplicate(
            node_id,
            text_normalized,
            position.lat,
            position.lon,
            time_bucket,
        ):
            return "osmnote_duplicate", MSG_DUPLICATE(locale)

        # Count only a note that passed text and GPS checks and is not a duplicate.
        allowed, rate_limit_msg = self.rate_limiter.check_rate_limit(node_id, locale or "es")
        if not allowed:
            return "osmnote_reject", rate_limit_msg

        # Log position used for note (helps debug wrong/missing position)
        pos_age_s = self.position_cache.get_age(node_id) if not use_message_position else None
        logger.info(
            f"Creating OSM note for {node_id}: lat={position.lat}, lon={position.lon}, "
            f"position_source={position_source}, pos_age_sec={pos_age_s}, approximate={is_approximate}"
            + (f", approach={approach_text}" if approach_text else "")
        )

        # Create note
        local_queue_id = self.db.create_note(
            node_id=node_id,
            lat=position.lat,
            lon=position.lon,
            text_original=text,
            text_normalized=text_normalized,
            reporter_alias=self.db.get_reporter_alias(node_id),
            approach_text=approach_text,
        )

        if not local_queue_id:
            return "osmnote_error", _("❌ Error al crear nota.", locale)

        # Return queued status with queue_id for extraction
        return "osmnote_queued", local_queue_id
