"""Shared enrichment constants, Russian labels and error classifications."""

from __future__ import annotations

MUSICBRAINZ_BASE = "https://musicbrainz.org/ws/2/"
COVERART_BASE = "https://coverartarchive.org/"
ACOUSTID_BASE = "https://api.acoustid.org/v2/"

REASON_LABELS = {
    "version_mismatch": "Отличается версия трека",
    "multiple_editions": "Несколько изданий",
    "artist_mismatch": "Отличается исполнитель",
    "duration_mismatch": "Отличается длительность",
}
REASON_ORDER = (
    "version_mismatch",
    "multiple_editions",
    "artist_mismatch",
    "duration_mismatch",
)
ALLOWED_TAG_FIELDS = ("title", "artist", "album", "genre", "year")
SOURCE_LABEL_MB = "MusicBrainz"
SOURCE_LABEL_CAA = "Cover Art Archive"
SOURCE_LABEL_ACOUSTID = "AcoustID"

PROPOSAL_ACTIONS = ("tags", "cover")
JOB_STATES = (
    "queued",
    "leased",
    "processing",
    "staging",
    "proposal",
    "no_match",
    "complete",
    "rejected",
    "deferred",
    "error",
    "cancelled",
)
TERMINAL_JOB_STATES = (
    "proposal",
    "no_match",
    "complete",
    "rejected",
    "error",
    "cancelled",
)

ERROR_TRANSIENT = "transient"
ERROR_PERMANENT = "permanent"
ERROR_CONFIG = "config"
ERROR_AUTH = "auth"

REASON_MESSAGES = {
    "user_key_required": "Распознавание по аудио недоступно: нужен ключ AcoustID.",
    "invalid_key": "Ключ AcoustID отклонён источником.",
    "fpcalc_unavailable": "Распознавание по аудио недоступно: не найден fpcalc.",
    "audio_disabled": "Распознавание по аудио отключено.",
    "provider_auth": "Источник временно отклонил авторизацию.",
    "provider_rate_limited": "Источник ограничил частоту запросов.",
    "provider_unavailable": "Источник временно недоступен.",
    "provider_invalid_response": "Источник вернул некорректный ответ.",
    "cover_too_large": "Обложка превышает допустимый размер.",
    "cover_invalid": "Обложка не прошла проверку изображения.",
    "disk_full": "Недостаточно свободного места для обложки.",
    "disallowed_host": "Адрес источника не разрешён.",
    "config_changed": "Настройки поиска изменились.",
    "track_changed": "Трек изменился во время поиска.",
}
