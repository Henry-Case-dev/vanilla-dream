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
  PublicOrigin,
} from '../lib/types';

function tone(status: string | null | undefined, stale = false) {
  if (stale) return 'warning';
  switch (status) {
    case 'online': case 'synchronized': return 'success';
    case 'offline': case 'dns_error': case 'https_error': case 'undelegated': return 'danger';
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
  const aaaa = observer.records.find((record) => record.name === 'AAAA');
  const localA = origin.records.find((record) => record.name === 'A');
  const localAAAA = origin.records.find((record) => record.name === 'AAAA');
  return a.addresses.join(',') !== (localA?.addresses ?? []).join(',')
    || (aaaa?.status ?? null) !== (localAAAA?.status ?? null) ? 'degraded' : 'online';
}

function domainStatus(origin: PublicOrigin, stale: boolean): string {
  if (stale || origin.status === 'stale') return 'Нет свежих данных';
  if (!origin.checkedAt || !Number.isFinite(Date.parse(origin.checkedAt))) return 'Не проверено';
  if (expired(origin.checkedAt)) return 'Нет свежих данных';
  if (origin.status === 'online') return 'Доступен';
  if (origin.status === 'dns_error') return 'Ошибка DNS';
  if (origin.status === 'https_error') return 'Ошибка HTTPS';
  if (origin.status === 'offline') return 'Недоступен';
  if (origin.status === 'degraded') return 'Доступность различается';
  return 'Нет результата';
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

function safeReason(reason: string | null): string | null {
  if (!reason) return null;
  switch (reason) {
    case 'query_failed': return 'Не удалось получить DNS-ответ.';
    case 'not_authoritative': return 'Сервер не подтвердил авторитетный ответ.';
    case 'primary_serial_unknown': return 'Serial исходной зоны не получен.';
    case 'serial_mismatch': return 'Serial зоны не совпадает с исходной.';
    case 'ns_rrset_mismatch': return 'Список NS отличается от ожидаемого.';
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
  switch (error) {
    case 'unconfigured': return 'Домен для проверки регистрации не настроен.';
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

function OriginRow({ origin, stale }: { origin: PublicOrigin; stale: boolean }) {
  const toast = useToast();
  return (
    <div className="domain-row">
      <div className="domain-row__name">
        <strong>{origin.label}</strong>
        <span>{origin.primary ? 'Основной адрес' : 'Резервный адрес'}</span>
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

export function DomainsCard({ refreshToken }: { refreshToken: number }) {
  const [status, setStatus] = useState<AdminOriginsStatus | null>(null);
  const [checking, setChecking] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const active = useRef<{ controller: AbortController; manual: boolean } | null>(null);

  const load = useCallback(async (manual = false) => {
    if (active.current?.manual) return;
    active.current?.controller.abort();
    const controller = new AbortController();
    active.current = { controller, manual };
    setChecking(manual);
    try {
      const result = await api.admin.origins(manual, controller.signal);
      if (controller.signal.aborted) return;
      setStatus(result);
      setError(null);
    } catch {
      if (!controller.signal.aborted) setError(manual ? 'Не удалось проверить DNS. Повторите проверку.' : 'Не удалось обновить список адресов.');
    } finally {
      if (!controller.signal.aborted) {
        active.current = null;
        setChecking(false);
      }
    }
  }, []);

  useEffect(() => { void load(); }, [load, refreshToken]);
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
    : !providers || !observed ? 'DNS-провайдеры: Не проверено'
    : checkedProviders < providers.length
      ? `Проверено DNS-провайдеров: ${checkedProviders} из ${providers.length}; готовы: ${readyProviders}`
      : `DNS-провайдеры готовы: ${readyProviders} из ${providers.length}`;
  const registration = status?.registration ?? null;
  const registrationStale = Boolean(error || expired(registration?.checkedAt ?? null, 36 * 3600_000));
  // Ошибка проверки автопродления относится к моменту проверки. Без свежей
  // отметки это историческое наблюдение, а не текущее состояние регистрации.
  const registrationFresh = Boolean(registration?.checkedAt) && !registrationStale;
  const autoRenewUnsupported =
    registrationFresh && registration?.error === 'renewal_unsupported';
  const registrationTerm = registration?.neverExpires === true
    ? 'Бессрочный'
    : registration?.expiresAt
      ? formatDateTime(registration.expiresAt)
      : 'Не проверено';
  const autoRenew = registrationStale || registration?.error ? 'Автопродление: нет данных'
    : registration?.autoRenew === true
    ? 'Автопродление включено'
    : registration?.autoRenew === false
      ? 'Автопродление выключено'
      : 'Автопродление: не проверено';

  return (
    <Panel className="settings-panel domains-card">
      <div className="panel-head">
        <div><h2 className="panel-title">Домены и доступность</h2></div>
        <Button size="sm" disabled={!status} onClick={() => void load(true)} loading={checking}>
          {checking ? 'Проверяем…' : 'Проверить'}
        </Button>
      </div>
      {!origins ? error ? <ErrorState message={error} onRetry={() => void load()} />
        : <LoadingState label="Загружаем адреса…" rows={2} /> : (
        <div className="domains-card__body">
          <div className="domain-list">
            {!origins.length && <p>Адреса не настроены.</p>}
            {origins.map((origin) => <OriginRow key={origin.origin} origin={origin} stale={originStale(origin)} />)}
          </div>
          <div className="domain-card__summary">
            <p data-tone={staleTopology ? 'warning' : !observed ? 'neutral'
              : readyProviders === providers?.length ? 'success' : 'warning'}>{dnsSummary}</p>
            <p>{checked ? `Проверено: ${formatDateTime(checked)}` : 'Проверок пока не было'}</p>
            {error && <p className="domain-card__error" role="alert">{error}</p>}
          </div>
        </div>
      )}
      <details className="domain-card__details">
        <summary>Подробности DNS</summary>
        <div className="domain-detail">
          <strong>Регистрация домена в DNSHE</strong>
          <p>{registration?.domain ?? 'Домен: не проверено'}</p>
          {registrationStale && <p>Нет свежих данных о регистрации.</p>}
          <p>Срок: {registrationTerm}</p>
          {autoRenewUnsupported
            ? <p>Автопродление не поддерживается.</p>
            : <p>{autoRenew}</p>}
          {registration?.checkedAt && <p>Проверено: {formatDateTime(registration.checkedAt)}</p>}
          {registration?.lastSuccessAt && <p>Последняя успешная проверка: {formatDateTime(registration.lastSuccessAt)}</p>}
          {registration?.error && registration.error !== 'renewal_unsupported' &&
            <p role="alert">{registrationError(registration.error)}</p>}
        </div>
        <div className="domain-detail">
          <strong>Исходная зона</strong>
          <p data-tone={tone(status?.hiddenPrimary?.status, hiddenPrimaryStale)}>Состояние: {hiddenPrimaryStale ? 'Нет свежих данных' : serverStatus(status?.hiddenPrimary?.status ?? null)}</p>
          {status?.hiddenPrimary?.serial && <p>Serial: {status.hiddenPrimary.serial}</p>}
          {status?.hiddenPrimary?.checkedAt && <p>Проверено: {formatDateTime(status.hiddenPrimary.checkedAt)}</p>}
        </div>
        <div className="domain-detail">
          <strong>Авторитетные DNS</strong>
          {!providers ? <p>Не проверено</p> : providers.length === 0 ? <p>Не настроено</p> : providers.map((provider) => (
            <details key={provider.name ?? providerStatus(provider)} className="domain-detail__provider">
              <summary data-tone={tone(provider.status, providerStale(provider))}>{provider.name ?? 'Провайдер'}: {providerStale(provider) ? 'Нет свежих данных' : providerStatus(provider)}</summary>
              <p>Делегирован: {providerStale(provider) ? 'нет свежих данных' : provider.delegated === true ? 'да' : provider.delegated === false ? 'нет' : 'не проверено'}</p>
              {provider.servers.map((server, index) => <p key={`${server.name ?? 'server'}-${index}`}>
                <span data-tone={tone(server.status, Boolean(error || expired(server.checkedAt)))}>
                  {server.name ?? 'Сервер'}: {error || expired(server.checkedAt) ? 'Нет свежих данных' : serverStatus(server.status)}
                </span>
                {server.serial ? `, serial ${server.serial}` : ''}
                {server.lastSuccessAt ? `, последняя успешная проверка ${formatDateTime(server.lastSuccessAt)}` : ''}
                {server.checkedAt ? `, проверено ${formatDateTime(server.checkedAt)}` : ''}
                {safeReason(server.reason) ? `, ${safeReason(server.reason)}` : ''}
              </p>)}
            </details>
          ))}
        </div>
        <div className="domain-detail">
          <strong>Родительское делегирование</strong>
          <p data-tone={tone(status?.delegation?.status, delegationStale)}>Состояние: {delegationStale ? 'Нет свежих данных' : delegationStatus(status?.delegation?.status)}</p>
          {status?.delegation?.checkedAt && <p>Проверено: {formatDateTime(status.delegation.checkedAt)}</p>}
          {status?.delegation?.ns.length ? <p>NS: {status.delegation.ns.join(', ')}</p> : null}
          {status?.delegation && <p>DNSSEC: {status.delegation.dsPresent === true ? 'DS есть' : status.delegation.dsPresent === false ? 'DS нет' : 'не проверено'}</p>}
        </div>
        {origins?.map((origin) => <div className="domain-detail" key={origin.origin}>
          <strong>{origin.label}</strong>
          {originStale(origin) && <p>Нет свежих данных, показаны последние ответы.</p>}
          {origin.records.map((record) => <p key={record.name}>
            <span data-tone={tone(record.name === 'AAAA' && record.status === 'offline' ? null : record.status, originStale(origin))}>{record.name}: {record.status === 'online' ? record.addresses.join(', ') || 'есть ответ'
                : record.status === 'offline' ? 'нет записи' : record.status === 'unknown' ? 'нет данных'
                : 'не проверено'}</span>
          </p>)}
          {origin.observers.map((observer, index) => {
            const server = observerServer(observer);
            return <p key={`${server ?? 'observer'}-${index}`}>
              <span data-tone={tone(observerTone(observer, origin), originStale(origin))}>
                Наблюдатель {server ?? index + 1}: {observerStatus(observer)}
              </span>
            </p>;
          })}
          <p data-tone={originStale(origin) ? 'warning' : !origin.httpsChecked ? 'neutral' : origin.httpsStatusCode === 200 ? 'success' : 'danger'}>
            HTTPS: {!origin.httpsChecked ? 'не проверено' : origin.httpsStatusCode ?? 'ответ не получен'}
          </p>
          {origin.checkedAt && <p>Проверено: {formatDateTime(origin.checkedAt)}</p>}
        </div>)}
        {status?.configOnly && <p>Новые адреса добавляются через конфигурацию сервера.</p>}
      </details>
    </Panel>
  );
}
