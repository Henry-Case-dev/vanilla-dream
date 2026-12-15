import { useCallback, useEffect, useRef, useState } from 'react';
import { ExternalLink } from 'lucide-react';
import { Button, Panel } from '../components/ui';
import { ErrorState, LoadingState } from '../components/States';
import { CopyButton } from '../components/CopyButton';
import { useToast } from '../components/Toasts';
import { api, observerServer } from '../lib/api';
import type {
  AdminOriginsStatus,
  AuthoritativeDnsProvider,
  DomainRegistration,
  OriginBroadcast,
  OriginCertificateStatus,
  PublicOrigin,
} from '../lib/types';

function tone(status: string | null | undefined, stale = false) {
  if (stale) return 'warning';
  switch (status) {
    case 'online': case 'synchronized': return 'success';
    case 'offline': case 'dns_error': case 'https_error': case 'page_error': case 'api_error':
    case 'undelegated': return 'danger';
    case 'partial': case 'lagging': case 'pending': case 'degraded': case 'stale': return 'warning';
    default: return 'neutral';
  }
}

const localDateTime = new Intl.DateTimeFormat('ru-RU', { dateStyle: 'medium', timeStyle: 'short' });
const formatDateTime = (value: string) => localDateTime.format(new Date(value));

function expired(stamp: string | null, maxAge = 15 * 60_000) {
  if (!stamp) return false;
  const age = Date.now() - Date.parse(stamp);
  return !Number.isFinite(age) || age < 0 || age > maxAge;
}

function observerStatus(observer: PublicOrigin['observers'][number]): string {
  const a = observer.records.find((record) => record.name === 'A');
  if (!a || a.status === 'unknown') return 'Нет данных';
  if (a.status === 'offline') return 'Ошибка DNS';
  return observer.records.map((record) =>
    `${record.name}: ${record.status === 'online' ? record.addresses.join(', ') || 'есть ответ'
      : record.status === 'offline' ? 'нет записи' : 'нет данных'}`).join(', ');
}

function observerTone(observer: PublicOrigin['observers'][number], origin: PublicOrigin): string {
  const a = observer.records.find((record) => record.name === 'A');
  if (a?.status === 'offline') return 'dns_error';
  if (!a || a.status !== 'online') return 'unknown';
  const localA = origin.records.find((record) => record.name === 'A');
  return a.addresses.join(',') !== (localA?.addresses ?? []).join(',') ? 'degraded' : 'online';
}

export function domainStatus(origin: PublicOrigin, stale: boolean): string {
  if (stale || origin.status === 'stale') return 'Нет свежих данных';
  if (!origin.checkedAt || !Number.isFinite(Date.parse(origin.checkedAt))) return 'Не проверено';
  if (expired(origin.checkedAt)) return 'Нет свежих данных';
  if (origin.status === 'online') return 'Доступен';
  if (origin.status === 'dns_error') return 'Ошибка DNS';
  if (origin.status === 'https_error') return 'Ошибка HTTPS';
  if (origin.status === 'page_error') return 'Ошибка страницы';
  if (origin.status === 'api_error') return 'Ошибка API';
  if (origin.status === 'offline') return 'Недоступен';
  if (origin.status === 'degraded') return 'Доступность различается';
  return 'Не проверено';
}

function delegationStatus(status: string | null | undefined) {
  switch (status) {
    case 'synchronized': return 'NS совпадают';
    case 'partial': return 'Список NS отличается от ожидаемого';
    case 'offline': return 'Нет записей NS';
    case 'undelegated': return 'Настроенные NS не делегированы';
    default: return 'Не проверено';
  }
}

function serverStatus(status: string | null): string {
  switch (status) {
    case 'online': return 'Доступен';
    case 'offline': return 'Недоступен';
    case 'lagging': return 'Отстаёт';
    case 'partial': return 'Частично отвечает';
    case 'synchronized': return 'Синхронизирован';
    case 'pending': return 'Ожидает проверки';
    default: return 'Не проверено';
  }
}

export function safeReason(reason: string | null): string | null {
  if (!reason) return null;
  switch (reason) {
    case 'query_failed': return 'Не удалось получить DNS-ответ.';
    case 'not_authoritative': return 'Сервер не подтвердил авторитетный ответ.';
    case 'primary_serial_unknown': return 'Serial исходной зоны не получен.';
    case 'serial_mismatch': return 'Serial зоны не совпадает с исходной.';
    case 'ns_rrset_mismatch': return 'Список NS отличается от ожидаемого.';
    case 'ns_rrset_missing': return 'Сервер не вернул список NS.';
    case 'apex_a_mismatch': return 'A-запись apex отличается от ожидаемого адреса.';
    case 'apex_address_unconfigured': return 'Ожидаемый IPv4 станции не настроен.';
    case 'soa_owner_mismatch': return 'SOA не принадлежит ожидаемой зоне.';
    case 'service_inactive': return 'Служба остановлена.';
    case 'zone_file_unavailable': return 'Файл зоны недоступен.';
    case 'check_timeout': return 'Время проверки истекло.';
    case 'check_failed': return 'Проверка не удалась.';
    case 'cancelled': return 'Проверка отменена.';
    case 'https_probe_failed': return 'Не удалось проверить HTTPS.';
    case 'dns_resolver_failed': return 'DNS-резолвер не ответил.';
    default: return 'Подробности проверки недоступны.';
  }
}

function registrationError(error: string): string {
  // Backend normally sends a human-readable message; these keys keep an older
  // or partial DTO readable without exposing a raw machine code.
  switch (error) {
    case 'unconfigured': return 'Домен для проверки регистрации не настроен.';
    case 'credentials': return 'DNSHE отклонил запрос. Проверьте доступ к API.';
    case 'policy': return 'Условия бесплатного продления не подтверждены.';
    case 'paid': return 'DNSHE указал платное продление. Проверьте условия в кабинете.';
    case 'charge': return 'Нулевая стоимость не подтверждена. Проверьте списания в DNSHE.';
    case 'limited': return 'DNSHE ограничил частоту запросов. Проверка повторится позже.';
    case 'state': return 'Проверьте срок и статус домена в DNSHE.';
    case 'window': return 'DNSHE пока не разрешает продление.';
    case 'ambiguous': return 'Проверьте срок и списания в DNSHE. Повторное продление приостановлено.';
    case 'unavailable': return 'Нет свежих данных DNSHE.';
    case 'unverified': return 'Регистрация не подтверждена.';
    case 'domain_mismatch': return 'Имя домена в наблюдении не совпадает с настройкой.';
    default: return error;
  }
}

function providerStatus(provider: AuthoritativeDnsProvider): string {
  switch (provider.status) {
    case 'synchronized': return 'Синхронизирован';
    case 'pending': return 'Ожидает подтверждения';
    case 'lagging': return 'Отстаёт';
    case 'partial': return 'Частичная деградация';
    case 'undelegated': return 'Не делегирован';
    case 'offline': return 'Недоступен';
    default: return 'Не проверено';
  }
}

function providerReady(provider: AuthoritativeDnsProvider): boolean {
  return provider.status === 'synchronized' && provider.delegated === true;
}

/**
 * Owner §13.4: only a currently verified HTTPS origin may become primary.
 * Every mandatory structured probe (DNS, TLS connection, certificate, public
 * page and API) must be present and healthy; legacy snapshots that only carry
 * https/A fields are displayed but never eligible.
 */
export function primaryEligible(origin: PublicOrigin, stale: boolean): boolean {
  const certificateExpiry = origin.certificateExpiresAt
    ? Date.parse(origin.certificateExpiresAt)
    : Number.NaN;
  return !stale
    && Boolean(origin.checkedAt)
    && !expired(origin.checkedAt)
    && origin.status === 'online'
    && origin.httpsChecked
    && origin.dnsChecked
    && origin.pageChecked
    && origin.apiChecked
    && origin.connectionChecked
    && origin.httpsStatusChecked
    && origin.certificateChecked
    && origin.httpsStatusCode === 200
    && origin.pageStatusCode === 200
    && origin.pageState === 'ok'
    && origin.apiState === 'ok'
    && origin.dnsStatus === 'ok'
    && origin.dnsExpectedIpv4 !== null
    && origin.httpsError === null
    && origin.connectionStatus === 'ok'
    && (origin.certificateStatus === 'valid' || origin.certificateStatus === 'expiring')
    && Number.isFinite(certificateExpiry)
    && certificateExpiry > Date.now();
}

interface BroadcastCopy {
  label: string;
  tone: string;
}

function broadcastCopy(broadcast: OriginBroadcast | null, stale: boolean): BroadcastCopy {
  if (stale) return { label: 'Нет свежих данных', tone: 'warning' };
  if (!broadcast) return { label: 'Нет данных', tone: 'neutral' };
  switch (broadcast.state) {
    case 'no_stations': return { label: 'Станций нет', tone: 'neutral' };
    case 'on_air': return { label: 'В эфире', tone: 'success' };
    case 'stopped': return { label: 'Остановлено намеренно', tone: 'neutral' };
    case 'unavailable': return { label: 'Вещание не идёт', tone: 'danger' };
    case 'degraded': return { label: 'Часть станций недоступна', tone: 'warning' };
    default: return { label: 'Нет данных', tone: 'neutral' };
  }
}

function broadcastCounts(broadcast: OriginBroadcast | null): string | null {
  if (!broadcast || broadcast.stationsTotal === undefined || broadcast.stationsTotal === null) {
    return null;
  }
  return `Станций: ${broadcast.stationsTotal}, в эфире: ${broadcast.onAir ?? 0}, `
    + `остановлено: ${broadcast.stopped ?? 0}, недоступно: ${broadcast.unavailable ?? 0}`;
}

function dnsCopy(origin: PublicOrigin, stale: boolean): BroadcastCopy {
  if (stale) return { label: 'Нет свежих данных', tone: 'warning' };
  if (!origin.checkedAt) return { label: 'Не проверено', tone: 'neutral' };
  switch (origin.dnsStatus) {
    case 'ok': return { label: 'OK', tone: 'success' };
    case 'mismatch': return { label: 'Не совпадает', tone: 'danger' };
    case 'unconfigured': return { label: 'Не настроено', tone: 'neutral' };
    default: return { label: 'Нет данных', tone: 'neutral' };
  }
}

function httpsCopy(origin: PublicOrigin, stale: boolean): BroadcastCopy {
  if (stale) return { label: 'Нет свежих данных', tone: 'warning' };
  if (!origin.httpsChecked) return { label: 'Не проверено', tone: 'neutral' };
  if (origin.httpsError === 'certificate_expired' || origin.httpsError === 'certificate_invalid') {
    return { label: 'Ошибка сертификата', tone: 'danger' };
  }
  if (origin.httpsError === 'connection_timeout' || origin.connectionStatus === 'timeout') {
    return { label: 'Тайм-аут подключения', tone: 'danger' };
  }
  if (origin.httpsError === 'connection_failed' || origin.connectionStatus === 'error') {
    return { label: 'Ошибка HTTPS', tone: 'danger' };
  }
  if (origin.connectionStatus === 'ok') return { label: 'OK', tone: 'success' };
  if (origin.certificateStatus === 'expired' || origin.certificateStatus === 'invalid') {
    return { label: 'Ошибка сертификата', tone: 'danger' };
  }
  if (origin.status === 'https_error') return { label: 'Ошибка HTTPS', tone: 'danger' };
  return { label: 'Нет данных', tone: 'neutral' };
}

function checkCopy(
  origin: PublicOrigin,
  stale: boolean,
  kind: 'page' | 'api',
): BroadcastCopy {
  if (stale) return { label: 'Нет свежих данных', tone: 'warning' };
  if (!origin.checkedAt) return { label: 'Не проверено', tone: 'neutral' };
  const state = kind === 'page' ? origin.pageState : origin.apiState;
  const code = kind === 'page' ? origin.pageStatusCode : origin.httpsStatusCode;
  switch (state) {
    case 'ok': return { label: code === null ? 'OK' : String(code), tone: 'success' };
    case 'http_error': return { label: code === null ? 'Ошибка' : `Ошибка (${code})`, tone: 'danger' };
    case 'invalid': return { label: 'Некорректный ответ', tone: 'danger' };
    case 'unavailable': return { label: kind === 'page' ? 'Недоступна' : 'Недоступен', tone: 'danger' };
    default: return { label: 'Не проверено', tone: 'neutral' };
  }
}

function certificateCopy(
  status: OriginCertificateStatus | null,
  expiresAt: string | null,
  stale: boolean,
): BroadcastCopy {
  if (stale) return { label: 'Нет свежих данных', tone: 'warning' };
  if (!status) return { label: 'Не проверено', tone: 'neutral' };
  const suffix = expiresAt && Number.isFinite(Date.parse(expiresAt))
    ? `, до ${formatDateTime(expiresAt)}`
    : '';
  switch (status) {
    case 'valid': return { label: `Действителен${suffix}`, tone: 'success' };
    case 'expiring': return { label: `Истекает${suffix}`, tone: 'warning' };
    case 'expired': return { label: 'Истёк', tone: 'danger' };
    case 'invalid': return { label: 'Недействителен', tone: 'danger' };
    default: return { label: 'Нет данных', tone: 'neutral' };
  }
}

interface RenewalCopy {
  label: string;
  tone: string;
  note: string | null;
  error: string | null;
}

/** DNSHE пока отдаёт готовый текст ошибки; error_code поддержан опционально. */
const RENEWAL_WINDOW_MESSAGE = 'DNSHE пока не разрешает продление.';
const CHARGE_WARNING = 'Бесплатность последнего продления не подтверждена ответом DNSHE.';

export function renewalCopy(
  registration: DomainRegistration | null,
  stale: boolean,
): RenewalCopy {
  if (!registration) {
    // No registration DTO means the monitor has no domain/configuration.
    return { label: 'Не настроено', tone: 'neutral', note: null, error: null };
  }
  const code = registration.errorCode;
  const error = registration.error;
  const state = registration.state;
  const configured = code === 'unconfigured' || error === 'unconfigured';
  if (!registration.domain || state === 'unconfigured' || configured) {
    return { label: 'Не настроено', tone: 'neutral', note: null, error: null };
  }
  if (state === 'manual') {
    return { label: 'Не настроено', tone: 'neutral', note: null, error: null };
  }
  const window = code === 'window' || error === 'window'
    || error === RENEWAL_WINDOW_MESSAGE;
  const unsupported = code === 'renewal_unsupported' || error === 'renewal_unsupported';
  // A stale observation or a confirmed stale state wins over every claim of
  // health, including a permanent domain.
  if (stale || state === 'stale') {
    return { label: 'Нет свежих данных', tone: 'neutral', note: null, error: null };
  }
  // A real problem must never be hidden by neverExpires or "not required".
  if (state === 'attention') {
    if (window) {
      return { label: 'Автопродление включено', tone: 'success', note: null, error: null };
    }
    if (registration.chargeUnconfirmed && !error) {
      return {
        label: 'Требует внимания',
        tone: 'warning',
        note: registration.warning ?? CHARGE_WARNING,
        error: null,
      };
    }
    return {
      label: 'Требует внимания',
      tone: 'warning',
      note: registration.warning,
      error: error
        ? registrationError(error)
        : (registration.chargeUnconfirmed ? CHARGE_WARNING : 'Проверка продления не завершена.'),
    };
  }
  // No observation at all (the real backend DTO also carries
  // error='Нет свежих данных DNSHE.'/error_code='unavailable' here) is a
  // neutral absence, not a confirmed problem.
  if (!registration.checkedAt || state === 'no_data') {
    return { label: 'Нет свежих данных', tone: 'neutral', note: null, error: null };
  }
  if (error && !unsupported && !window) {
    return {
      label: 'Требует внимания',
      tone: 'warning',
      note: null,
      error: registrationError(error),
    };
  }
  // Only a confirmed current read may claim that renewal is unnecessary or
  // that a closed window keeps automatic renewal enabled.
  // A closed renewal window is a normal scheduling state, not an error.
  if (window) {
    return { label: 'Автопродление включено', tone: 'success', note: null, error: null };
  }
  if (state === 'not_required' || registration.neverExpires === true) {
    return { label: 'Продление не требуется', tone: 'neutral', note: null, error: null };
  }
  if (unsupported) {
    return {
      label: 'Не настроено',
      tone: 'neutral',
      note: 'Автопродление не поддерживается.',
      error: null,
    };
  }
  if (state === 'automatic') {
    return { label: 'Автопродление включено', tone: 'success', note: null, error: null };
  }
  // Snapshots without the extended `state` field keep the previous contract.
  if (registration.autoRenew === true) {
    return { label: 'Автопродление включено', tone: 'success', note: null, error: null };
  }
  if (registration.autoRenew === false) {
    return { label: 'Не настроено', tone: 'neutral', note: null, error: null };
  }
  return { label: 'Нет свежих данных', tone: 'neutral', note: null, error: null };
}

function latestTimestamp(status: AdminOriginsStatus | null): string | null {
  if (!status) return null;
  const candidates: string[] = [];
  const add = (value: string | null): void => {
    if (value && Number.isFinite(Date.parse(value))) candidates.push(value);
  };
  status.origins.forEach((origin) => add(origin.checkedAt));
  add(status.registration?.checkedAt ?? null);
  add(status.hiddenPrimary?.checkedAt ?? null);
  add(status.delegation?.checkedAt ?? null);
  status.providers?.forEach((provider) => provider.servers.forEach((server) => add(server.checkedAt)));
  return candidates.reduce<string | null>((latest, value) =>
    !latest || Date.parse(value) > Date.parse(latest) ? value : latest, null);
}

function OriginRow({
  origin,
  stale,
}: {
  origin: PublicOrigin;
  stale: boolean;
}) {
  const toast = useToast();
  const dns = dnsCopy(origin, stale);
  const https = httpsCopy(origin, stale);
  const page = checkCopy(origin, stale, 'page');
  const api = checkCopy(origin, stale, 'api');
  const certificate = certificateCopy(origin.certificateStatus, origin.certificateExpiresAt, stale);
  const broadcast = broadcastCopy(origin.broadcast, stale);
  return (
    <div className="domain-row">
      <div className="domain-row__name">
        <strong>{origin.label}</strong>
        <span>{origin.primary ? 'Основной адрес' : 'Резервный адрес'}</span>
        <div className="domain-row__statuses">
          <span data-part="dns" data-tone={dns.tone}>DNS: {dns.label}</span>
          <span data-part="https" data-tone={https.tone}>HTTPS: {https.label}</span>
          <span data-part="certificate" data-tone={certificate.tone}>
            Сертификат: {certificate.label}
          </span>
          <span data-part="page" data-tone={page.tone}>Страница: {page.label}</span>
          <span data-part="api" data-tone={api.tone}>API: {api.label}</span>
          <span className="domain-row__broadcast" data-part="broadcast" data-tone={broadcast.tone}>
            Эфир: {broadcast.label}
          </span>
        </div>
      </div>
      <span className="domain-row__status" role="status"
        data-tone={tone(origin.checkedAt ? origin.status : null, stale)}>{domainStatus(origin, stale)}</span>
      <div className="domain-row__actions">
        <CopyButton value={origin.origin} label={`Копировать адрес ${origin.label}`} showLabel={false}
          onCopied={() => toast.notify('success', 'Ссылка скопирована')} />
        <a className="icon-btn icon-btn--sm" href={origin.origin} target="_blank" rel="noreferrer noopener"
          aria-label={`Открыть ${origin.label} в новой вкладке`} title="Открыть сайт">
          <ExternalLink size={14} aria-hidden="true" />
        </a>
      </div>
    </div>
  );
}

export function DomainsCard({ refreshToken = 0 }: { refreshToken?: number }) {
  const [status, setStatus] = useState<AdminOriginsStatus | null>(null);
  const [checking, setChecking] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const active = useRef<{ controller: AbortController; manual: boolean } | null>(null);
  // Background refreshes must not replace the visible tree with an identical
  // payload: that would drop nothing React owns, but it still causes avoidable
  // layout work and can interrupt a focused draft or a scrolled card.
  const fingerprint = useRef<string | null>(null);

  const load = useCallback(async (manual = false, force = false) => {
    if (active.current?.manual) return;
    if (active.current && !force) return;
    active.current?.controller.abort();
    const controller = new AbortController();
    active.current = { controller, manual };
    if (manual) setChecking(true);
    try {
      const result = await api.platform.domains(manual, controller.signal);
      if (controller.signal.aborted) return;
      const next = JSON.stringify(result);
      if (fingerprint.current !== next) {
        fingerprint.current = next;
        setStatus(result);
      }
      setError(null);
    } catch {
      if (!controller.signal.aborted) {
        setError(manual
          ? 'Не удалось проверить DNS. Повторите проверку.'
          : 'Не удалось обновить список адресов.');
      }
    } finally {
      if (!controller.signal.aborted) {
        active.current = null;
        if (manual) setChecking(false);
      }
    }
  }, []);

  useEffect(() => { void load(false, true); }, [load, refreshToken]);
  useEffect(() => {
    const refresh = () => { if (document.visibilityState === 'visible') void load(); };
    const timer = window.setInterval(refresh, 30_000);
    document.addEventListener('visibilitychange', refresh);
    return () => {
      active.current?.controller.abort();
      active.current = null;
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', refresh);
    };
  }, [load]);

  const origins = status?.origins ?? null;
  const checked = latestTimestamp(status);
  const providers = status?.providers ?? null;
  const readyProviders = providers?.filter(providerReady).length ?? null;
  const checkedProviders = providers?.filter((provider) =>
    provider.servers.some((server) => server.checkedAt)).length ?? 0;
  const originStale = (origin: PublicOrigin) => Boolean(error || origin.status === 'stale' || expired(origin.checkedAt));
  const hiddenPrimaryStale = Boolean(error || expired(status?.hiddenPrimary?.checkedAt ?? null));
  const delegationStale = Boolean(error || expired(status?.delegation?.checkedAt ?? null));
  const providerStale = (provider: AuthoritativeDnsProvider) => Boolean(hiddenPrimaryStale || delegationStale ||
    provider.servers.some((server) => expired(server.checkedAt)));
  const staleTopology = Boolean(hiddenPrimaryStale || delegationStale || providers?.some(providerStale));
  const observed = checkedProviders > 0;
  const dnsSummary = staleTopology ? 'DNS-провайдеры: нет свежих данных'
    : providers?.length === 0 ? 'DNS-провайдеры не настроены'
    : !providers || !observed ? 'DNS-провайдеры: не проверено'
    : checkedProviders < providers.length
      ? `Проверено DNS-провайдеров: ${checkedProviders} из ${providers.length}; готовы: ${readyProviders}`
      : `DNS-провайдеры готовы: ${readyProviders} из ${providers.length}`;
  const registration = status?.registration ?? null;
  const registrationStale = Boolean(error || expired(registration?.checkedAt ?? null, 36 * 3600_000));
  const renewal = renewalCopy(registration, registrationStale);
  const registrationTerm = registration?.neverExpires === true
    ? 'Бессрочный'
    : registration?.expiresAt
      ? formatDateTime(registration.expiresAt)
      : 'Не проверено';
  const lastRenewalCheck = registration?.lastSuccessAt
    ? formatDateTime(registration.lastSuccessAt)
    : 'Нет данных';
  const renewalNote = renewal.note
    ?? (registration?.chargeUnconfirmed ? registration.warning : null);

  return (
    <Panel className="settings-panel domains-card">
      <div className="panel-head">
        <div><h2 className="panel-title">Домены и доступность</h2></div>
        <Button size="sm" disabled={!status} onClick={() => void load(true, true)} loading={checking}>
          {checking ? 'Проверяем…' : 'Проверить'}
        </Button>
      </div>
      {!origins ? error ? <ErrorState message={error} onRetry={() => void load()} />
        : <LoadingState label="Загружаем адреса…" rows={2} /> : (
        <div className="domains-card__body">
          <section className="domains-section domains-section--origins" aria-label="Адреса платформы">
            <h3 className="domains-section__title">Адреса платформы</h3>
            <div className="domain-list">
              {!origins.length && <p>Адреса не настроены.</p>}
              {origins.filter((origin) => origin.primary).map((origin) => (
                <OriginRow key={origin.origin} origin={origin} stale={originStale(origin)} />
              ))}
              {origins.some((origin) => !origin.primary) && (
                <details className="domain-list__reserves">
                  <summary>Резервные адреса</summary>
                  {origins.filter((origin) => !origin.primary).map((origin) => (
                    <OriginRow key={origin.origin} origin={origin} stale={originStale(origin)} />
                  ))}
                </details>
              )}
            </div>
            <p className="domains-note">
              {checked ? `Проверено: ${formatDateTime(checked)}` : 'Проверок пока не было'}
            </p>
            {error && <p className="domain-card__error" role="alert">{error}</p>}
          </section>

          <section className="domains-section domains-section--providers" aria-label="DNS-провайдеры">
            <h3 className="domains-section__title">DNS-провайдеры</h3>
            <p className="domains-note" data-tone={staleTopology ? 'warning' : !observed ? 'neutral'
              : readyProviders === providers?.length ? 'success' : 'warning'}>{dnsSummary}</p>
            {providers && providers.length > 0 && (
                <div className="dns-provider-list">
                  {providers.map((provider) => {
                    const stale = providerStale(provider);
                    return (
                      <div className="dns-provider" key={provider.name ?? providerStatus(provider)}>
                        <div className="dns-provider__head">
                          <strong>{provider.name ?? 'Провайдер'}</strong>
                          <span data-tone={tone(provider.status, stale)}>
                            {stale ? 'Нет свежих данных' : providerStatus(provider)}
                          </span>
                        </div>
                        <details className="dns-provider__details">
                          <summary>NS-серверы</summary>
                          <p>Делегирован: {stale ? 'нет свежих данных'
                            : provider.delegated === true ? 'да'
                              : provider.delegated === false ? 'нет' : 'не проверено'}</p>
                          {provider.servers.length === 0
                            ? <p>Серверы ещё не подключены.</p>
                            : provider.servers.map((server, index) => (
                              <p key={`${server.name ?? 'server'}-${index}`}>
                                <span data-tone={tone(server.status, Boolean(error || expired(server.checkedAt)))}>
                                  {server.name ?? 'Сервер'}: {error || expired(server.checkedAt)
                                    ? 'Нет свежих данных' : serverStatus(server.status)}
                                </span>
                                {server.serial ? `, serial ${server.serial}` : ''}
                                {server.lastSuccessAt
                                  ? `, последняя успешная проверка ${formatDateTime(server.lastSuccessAt)}`
                                  : ''}
                                {server.checkedAt ? `, проверено ${formatDateTime(server.checkedAt)}` : ''}
                                {safeReason(server.reason) ? `, ${safeReason(server.reason)}` : ''}
                              </p>
                            ))}
                        </details>
                      </div>
                    );
                  })}
                </div>
              )}
          </section>

          <section className="domains-section domains-section--registration" aria-label="Регистрация домена">
            <h3 className="domains-section__title">Регистрация домена</h3>
            {registrationStale && <p className="domains-note">Нет свежих данных о регистрации.</p>}
            <dl className="domains-facts">
              <div>
                <dt>Домен</dt>
                <dd>{registration?.domain ?? 'Не проверено'}</dd>
              </div>
              <div>
                <dt>Срок</dt>
                <dd>{registrationTerm}</dd>
              </div>
              <div>
                <dt>Автопродление</dt>
                <dd data-tone={renewal.tone}>
                  {renewal.label}
                  {renewalNote && <span className="domains-fact__note">{renewalNote}</span>}
                </dd>
              </div>
              <div>
                <dt>Последняя успешная проверка</dt>
                <dd>{lastRenewalCheck}</dd>
              </div>
            </dl>
            {renewal.error && <p role="alert">{renewal.error}</p>}
          </section>

          <details className="domain-card__details">
            <summary>Технические подробности</summary>
            <p className="domain-detail__hint">HTTPS проверяется с сервера платформы.</p>
            <div className="domain-detail">
              <strong>Исходная зона (Hidden Primary)</strong>
              <p data-tone={tone(status?.hiddenPrimary?.status, hiddenPrimaryStale)}>
                Состояние: {hiddenPrimaryStale ? 'Нет свежих данных'
                  : serverStatus(status?.hiddenPrimary?.status ?? null)}
              </p>
              {status?.hiddenPrimary?.serial && <p>SOA serial: {status.hiddenPrimary.serial}</p>}
              {status?.hiddenPrimary?.checkedAt
                && <p>Проверено: {formatDateTime(status.hiddenPrimary.checkedAt)}</p>}
            </div>
            <div className="domain-detail">
              <strong>Родительское делегирование</strong>
              <p data-tone={tone(status?.delegation?.status, delegationStale)}>
                Состояние: {delegationStale ? 'Нет свежих данных'
                  : delegationStatus(status?.delegation?.status)}
              </p>
              {status?.delegation?.checkedAt
                && <p>Проверено: {formatDateTime(status.delegation.checkedAt)}</p>}
              {status?.delegation?.ns.length ? <p>NS: {status.delegation.ns.join(', ')}</p> : null}
              {status?.delegation && <p>DNSSEC: {status.delegation.dsPresent === true ? 'DS есть'
                : status.delegation.dsPresent === false ? 'DS нет' : 'не проверено'}</p>}
            </div>
            {origins.map((origin) => {
              const stale = originStale(origin);
              const dns = dnsCopy(origin, stale);
              const https = httpsCopy(origin, stale);
              const page = checkCopy(origin, stale, 'page');
              const api = checkCopy(origin, stale, 'api');
              const certificate = certificateCopy(
                origin.certificateStatus,
                origin.certificateExpiresAt,
                stale,
              );
              const broadcast = broadcastCopy(origin.broadcast, stale);
              const counts = broadcastCounts(origin.broadcast);
              return (
                <div className="domain-detail" key={origin.origin}>
                  <strong>{origin.label}{origin.primary ? ' (основной адрес)' : ''}</strong>
                  {stale && <p>Нет свежих данных, показаны последние ответы.</p>}
                  <p data-tone={broadcast.tone}>Эфир: {broadcast.label}</p>
                  {counts && <p>{counts}</p>}
                  {origin.records.map((record) => (
                    <p key={record.name}>
                      <span data-tone={tone(
                        record.name === 'AAAA' && record.status === 'offline' ? null : record.status,
                        stale,
                      )}>
                        {record.name}: {record.status === 'online' ? record.addresses.join(', ') || 'есть ответ'
                          : record.status === 'offline' ? 'нет записи'
                            : record.status === 'unknown' ? 'нет данных' : 'не проверено'}
                      </span>
                    </p>
                  ))}
                  <p data-tone={dns.tone}>DNS: {dns.label}</p>
                  {origin.dnsExpectedIpv4 && <p>Ожидаемый IPv4: {origin.dnsExpectedIpv4}</p>}
                  {origin.observers.map((observer, index) => {
                    const server = observerServer(observer);
                    return (
                      <p key={`${server ?? 'observer'}-${index}`}>
                        <span data-tone={tone(observerTone(observer, origin), stale)}>
                          Наблюдатель {server ?? index + 1}: {observerStatus(observer)}
                        </span>
                      </p>
                    );
                  })}
                  <p data-tone={https.tone}>HTTPS: {https.label}</p>
                  <p data-tone={page.tone}>Страница: {page.label}</p>
                  <p data-tone={api.tone}>API: {api.label}</p>
                  {(origin.httpsStatusCode !== null || origin.pageStatusCode !== null) && (
                    <p>
                      Ответы: API {origin.httpsStatusCode ?? 'нет ответа'}, страница{' '}
                      {origin.pageStatusCode ?? 'нет ответа'}
                    </p>
                  )}
                  <p data-tone={certificate.tone}>Сертификат: {certificate.label}</p>
                  {origin.checkedAt && <p>Проверено: {formatDateTime(origin.checkedAt)}</p>}
                </div>
              );
            })}
            {status?.configOnly && <p>Новые адреса добавляются через конфигурацию сервера.</p>}
          </details>
        </div>
      )}
    </Panel>
  );
}
