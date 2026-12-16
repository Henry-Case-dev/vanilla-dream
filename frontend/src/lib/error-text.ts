const MAX_USER_ERROR_LENGTH = 240;

const RAW_ERROR_RE =
  /(traceback|exception|stderr|stdout|systemctl|liquidsoap command socket|errno|no such file or directory|permission denied|connection refused|connection reset|filenotfounderror|urlerror|runtimeerror|oserror|jsondecodeerror|failed to)/i;

const RAW_SYMBOLS = /[\\/`"'={}]/;

/**
 * Short user-facing text for backend-originated error fields.
 * Raw exceptions, paths, stderr/stdout and tracebacks are never shown: the
 * caller renders a short diagnostic id separately.
 */
export function safeErrorText(value: string | null | undefined): string | null {
  if (typeof value !== 'string') return null;
  const raw = value.trim();
  if (!raw) return null;
  const text = raw.split(/\s+/).filter(Boolean).join(' ');
  if (!text) return null;
  if (raw.includes('\n') || raw.includes('\r')) return 'Неизвестная ошибка';
  if (text.length > MAX_USER_ERROR_LENGTH) return 'Неизвестная ошибка';
  if (RAW_ERROR_RE.test(text)) return 'Неизвестная ошибка';
  if (RAW_SYMBOLS.test(raw)) return 'Неизвестная ошибка';
  return text;
}

/** Unknown/technical error text with an optional compact diagnostic id. */
export function unknownErrorText(diagnosticId?: string | null): string {
  const id = typeof diagnosticId === 'string' && diagnosticId.trim() ? diagnosticId.trim() : null;
  return id ? `Неизвестная ошибка (ID: ${id})` : 'Неизвестная ошибка';
}
