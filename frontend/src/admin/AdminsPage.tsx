import { useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  Ban,
  KeyRound,
  Plus,
  RefreshCw,
  Search,
  ShieldCheck,
  Trash2,
  UserCheck,
} from 'lucide-react';
import { Button, Panel, SelectField, Switch } from '../components/ui';
import { Modal } from '../components/Modal';
import { CopyButton } from '../components/CopyButton';
import { EmptyState, ErrorState, LoadingState } from '../components/States';
import { MenuButton } from '../components/Menu';
import { useToast } from '../components/Toasts';
import { api, ApiError, errorMessage, normalizeAdminAccount } from '../lib/api';
import { useAuth } from '../lib/auth';
import { useResource } from '../lib/hooks';
import { formatDateTime } from '../lib/format';
import { getOriginPool, originFromServerUrl } from '../lib/origins';
import { SettingsLayout } from './SettingsLayout';
import type {
  AdminAccount,
  InvitationCreated,
  InvitationState,
  ShareLinks,
  StationRef,
  StationSummary,
} from '../lib/types';

const TTL_OPTIONS = [
  { value: 24, label: '24 часа' },
  { value: 72, label: '72 часа' },
  { value: 168, label: '7 суток' },
];

function stationKey(station: { id: string | null; slug: string | null }): string {
  return station.id || station.slug || '';
}

function shareUrl(value: string | null, fallbackOrigin: string | null): string | null {
  if (!value) return null;
  if (/^https?:\/\//i.test(value)) return value;
  if (fallbackOrigin && value.startsWith('/')) {
    return `${fallbackOrigin.replace(/\/+$/, '')}${value}`;
  }
  return value;
}

function linkUrls(links: ShareLinks, token: string | null, kind: 'invite' | 'reset'): {
  primary: string | null;
  reserve: string | null;
} {
  const pool = getOriginPool();
  const roles = links.originRoles;
  const primaryOrigin = pool.primary ?? roles?.primary ?? null;
  const reserveOrigin = roles?.reserve[0] ?? pool.reserve[0] ?? null;
  const effectiveToken = links.token ?? token;
  const encoded = effectiveToken ? encodeURIComponent(effectiveToken) : '';
  let primary = shareUrl(links.primary, primaryOrigin ?? originFromServerUrl(links.primary));
  if (!primary && encoded) {
    const origin = primaryOrigin ?? window.location.origin;
    primary = `${origin.replace(/\/+$/, '')}/${kind}/${encoded}`;
  }
  let reserve = shareUrl(links.reserve, reserveOrigin ?? originFromServerUrl(links.reserve));
  if (!reserve && encoded) {
    const origin = reserveOrigin;
    if (origin) reserve = `${origin.replace(/\/+$/, '')}/${kind}/${encoded}`;
  }
  if (reserve && primary && reserve === primary) reserve = null;
  return { primary, reserve };
}

function ShareLinksView({
  links,
  token,
  kind,
}: {
  links: ShareLinks;
  token: string | null;
  kind: 'invite' | 'reset';
}) {
  const urls = linkUrls(links, token, kind);
  return (
    <div className="share-links">
      {urls.primary ? (
        <label className="share-links__row">
          <span className="field__label">Основная ссылка</span>
          <span className="share-links__input-row">
            <input
              className="input"
              readOnly
              value={urls.primary}
              aria-label="Основная ссылка"
              onFocus={(event) => event.currentTarget.select()}
            />
            <CopyButton value={urls.primary} label="Копировать ссылку" />
          </span>
        </label>
      ) : (
        <p className="form-error">Сервер не вернул ссылку</p>
      )}
      {urls.reserve && (
        <details className="share-links__details">
          <summary>Резервная ссылка</summary>
          <label className="share-links__row">
            <span className="field__label">Резервная ссылка</span>
            <span className="share-links__input-row">
              <input
                className="input"
                readOnly
                value={urls.reserve}
                aria-label="Резервная ссылка"
                onFocus={(event) => event.currentTarget.select()}
              />
              <CopyButton value={urls.reserve} label="Копировать резервную ссылку" />
            </span>
          </label>
        </details>
      )}
    </div>
  );
}

function StationPicker({
  stations,
  selected,
  onChange,
  label,
  disabled,
}: {
  stations: StationSummary[];
  selected: Set<string>;
  onChange: (next: Set<string>) => void;
  label: string;
  disabled?: boolean;
}) {
  const [query, setQuery] = useState('');
  const filtered = useMemo(() => {
    const needle = query.trim().toLowerCase();
    if (!needle) return stations;
    return stations.filter(
      (station) =>
        station.name.toLowerCase().includes(needle) || station.slug.toLowerCase().includes(needle),
    );
  }, [stations, query]);
  const allSelected = stations.length > 0 && stations.every((station) => selected.has(stationKey(station)));
  const toggle = (key: string, checked: boolean) => {
    const next = new Set(selected);
    if (checked) next.add(key);
    else next.delete(key);
    onChange(next);
  };
  const selectAll = () => {
    const next = new Set(selected);
    if (allSelected) stations.forEach((station) => next.delete(stationKey(station)));
    else stations.forEach((station) => next.add(stationKey(station)));
    onChange(next);
  };
  return (
    <div className="station-picker">
      <div className="station-picker__head">
        <span className="field__label">{label}</span>
        <label className="checkbox-row station-picker__all">
          <input
            type="checkbox"
            checked={allSelected}
            onChange={selectAll}
            disabled={disabled || stations.length === 0}
          />
          <span>Выбрать все</span>
        </label>
      </div>
      <div className="station-picker__search">
        <Search size={15} aria-hidden="true" />
        <input
          type="search"
          value={query}
          placeholder="Поиск станций"
          aria-label="Поиск станций"
          disabled={disabled}
          onChange={(event) => setQuery(event.target.value)}
        />
      </div>
      <div className="station-picker__list">
        {filtered.length === 0 ? (
          <p className="panel-note">{stations.length === 0 ? 'Нет станций' : 'Ничего не найдено'}</p>
        ) : (
          filtered.map((station) => {
            const key = stationKey(station);
            return (
              <label key={key} className="checkbox-row">
                <input
                  type="checkbox"
                  checked={selected.has(key)}
                  disabled={disabled}
                  onChange={(event) => toggle(key, event.target.checked)}
                />
                <span>
                  {station.name} <span className="muted">/{station.slug}</span>
                </span>
              </label>
            );
          })
        )}
      </div>
    </div>
  );
}

function InviteDialog({
  open,
  stations,
  onClose,
  onCreated,
}: {
  open: boolean;
  stations: StationSummary[];
  onClose: () => void;
  onCreated: () => void;
}) {
  const toast = useToast();
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [canCreate, setCanCreate] = useState(false);
  const [ttl, setTtl] = useState(72);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [created, setCreated] = useState<InvitationCreated | null>(null);
  const busyRef = useRef(false);

  useEffect(() => {
    if (!open) {
      setSelected(new Set());
      setCanCreate(false);
      setTtl(72);
      setBusy(false);
      setError(null);
      setCreated(null);
      busyRef.current = false;
    }
  }, [open]);

  const submit = async () => {
    if (busyRef.current || busy) return;
    if (selected.size === 0 && !canCreate) {
      setError('Выберите хотя бы одну станцию или разрешите создание радио');
      return;
    }
    busyRef.current = true;
    setBusy(true);
    setError(null);
    try {
      const result = await api.platform.invitations.create({
        stationIds: Array.from(selected),
        canCreate,
        ttlHours: ttl,
      });
      setCreated(result);
      toast.notify('success', 'Приглашение создано');
      onCreated();
    } catch (caught) {
      setError(errorMessage(caught));
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  };

  return (
    <Modal
      open={open}
      onClose={() => (busy ? undefined : onClose())}
      title={created ? 'Приглашение создано' : 'Пригласить администратора'}
      description={
        created
          ? 'Ссылка одноразовая. Передайте её администратору — она не отображается повторно.'
          : 'Одноразовая ссылка для входа и создания личного аккаунта.'
      }
      size="md"
      footer={
        created ? (
          <Button variant="primary" onClick={onClose}>
            Готово
          </Button>
        ) : (
          <>
            <Button variant="ghost" onClick={onClose} disabled={busy}>
              Отмена
            </Button>
            <Button variant="primary" onClick={() => void submit()} loading={busy}>
              Создать приглашение
            </Button>
          </>
        )
      }
    >
      {created ? (
        <div className="form-grid">
          <ShareLinksView links={created.links} token={created.links.token} kind="invite" />
          {created.links.expiresAt && (
            <p className="panel-note">Действует до: {formatDateTime(created.links.expiresAt)}</p>
          )}
          <p className="panel-note">
            Ваш выбор:{' '}
            {created.invitation.stations.length > 0
              ? created.invitation.stations.map((station) => station.name).join(', ')
              : 'без станций'}
            {created.invitation.canCreate ? ' · может создавать радио' : ''}.
          </p>
        </div>
      ) : (
        <div className="form-grid">
          <StationPicker
            stations={stations}
            selected={selected}
            onChange={setSelected}
            label="Доступ к станциям"
            disabled={busy}
          />
          <Switch
            checked={canCreate}
            onChange={setCanCreate}
            label="Может создавать радио"
            description="Сможет создать свои радиостанции и получит к ним доступ"
            disabled={busy}
          />
          <SelectField
            label="Срок действия"
            value={String(ttl)}
            onChange={(event) => setTtl(Number(event.target.value))}
            disabled={busy}
          >
            {TTL_OPTIONS.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </SelectField>
          {error && (
            <p className="form-error" role="alert">
              {error}
            </p>
          )}
        </div>
      )}
    </Modal>
  );
}

function EditAccessDialog({
  account,
  stations,
  onClose,
  onSaved,
  refreshAdmins,
}: {
  account: AdminAccount | null;
  stations: StationSummary[];
  onClose: () => void;
  onSaved: () => void;
  refreshAdmins: () => Promise<void>;
}) {
  const toast = useToast();
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [canCreate, setCanCreate] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [conflict, setConflict] = useState(false);
  const revisionRef = useRef<number | null>(null);
  const busyRef = useRef(false);
  const initialisedId = useRef<string | null>(null);

  useEffect(() => {
    if (!account) {
      initialisedId.current = null;
      return;
    }
    if (initialisedId.current === account.id) {
      // После конфликта/фонового обновления берём свежую revision, сохраняя черновик.
      if (account.revision !== null) revisionRef.current = account.revision;
      return;
    }
    initialisedId.current = account.id;
    const keys = new Set<string>();
    account.stations.forEach((ref) => {
      const match = stations.find(
        (station) => station.id === ref.id || station.slug === ref.slug,
      );
      keys.add(match ? stationKey(match) : stationKey(ref));
    });
    setSelected(keys);
    setCanCreate(account.canCreate);
    revisionRef.current = account.revision;
    setError(null);
    setConflict(false);
    setBusy(false);
    busyRef.current = false;
  }, [account, stations]);


  const save = async () => {
    if (!account || busyRef.current || busy) return;
    busyRef.current = true;
    setBusy(true);
    setError(null);
    try {
      await api.platform.accountUpdate(account.id, {
        stationIds: Array.from(selected),
        canCreate,
        revision: revisionRef.current,
      });
      toast.notify('success', 'Доступ обновлён');
      setConflict(false);
      onSaved();
      onClose();
    } catch (caught) {
      if (caught instanceof ApiError && caught.status === 409) {
        setConflict(true);
        setError(
          caught.code === 'account_blocked'
            ? 'Аккаунт заблокирован. Разблокируйте доступ, чтобы изменить назначения.'
            : 'Доступ уже изменён. Обновите данные и повторите.',
        );
        await refreshAdmins();
      } else {
        setError(errorMessage(caught));
      }
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  };

  return (
    <Modal
      open={account !== null}
      onClose={() => (busy ? undefined : onClose())}
      title={account ? `Изменить доступ: ${account.username}` : 'Изменить доступ'}
      description="Отметьте доступные станции и право создания."
      size="md"
      footer={
        <>
          <Button variant="ghost" onClick={onClose} disabled={busy}>
            Отмена
          </Button>
          <Button variant="primary" onClick={() => void save()} loading={busy}>
            Сохранить
          </Button>
        </>
      }
    >
      {account && (
        <div className="form-grid">
          <StationPicker
            stations={stations}
            selected={selected}
            onChange={(next) => {
              setConflict(false);
              setSelected(next);
            }}
            label="Станции"
            disabled={busy}
          />
          <Switch
            checked={canCreate}
            onChange={(value) => {
              setConflict(false);
              setCanCreate(value);
            }}
            label="Может создавать радио"
            disabled={busy}
          />
          {error && (
            <div className="banner banner--warning" role="alert">
              <AlertTriangle size={16} aria-hidden="true" />
              <div>
                <strong>{conflict ? 'Конфликт данных' : 'Ошибка'}</strong>
                <p>{error}</p>
              </div>
            </div>
          )}
        </div>
      )}
    </Modal>
  );
}

type AccountAction = 'block' | 'unblock' | 'delete';

interface ActionTarget {
  account: AdminAccount;
  action: AccountAction;
}

function accountActionErrorMessage(caught: unknown): string {
  if (caught instanceof ApiError) {
    if (caught.code === 'revision_conflict') {
      return 'Данные аккаунта уже изменились. Список обновлён. Повторите действие.';
    }
    if (caught.code === 'account_not_found') return 'Аккаунт уже удалён.';
    if (caught.code === 'account_not_blocked') return 'Аккаунт не заблокирован.';
    if (caught.code === 'account_blocked') return 'Аккаунт заблокирован.';
  }
  return errorMessage(caught);
}

export function AdminsPage() {
  const toast = useToast();
  const auth = useAuth();
  const [tab, setTab] = useState<'admins' | 'invitations'>('admins');
  const [refreshToken, setRefreshToken] = useState(0);
  const admins = useResource(() => api.platform.admins(), [refreshToken]);
  const invitations = useResource(() => api.platform.invitations.list(), [refreshToken]);

  const [inviteOpen, setInviteOpen] = useState(false);
  const [editAccountId, setEditAccountId] = useState<string | null>(null);
  const [resetTarget, setResetTarget] = useState<AdminAccount | null>(null);
  const [resetBusy, setResetBusy] = useState(false);
  const [resetLinks, setResetLinks] = useState<ShareLinks | null>(null);
  const [resetError, setResetError] = useState<string | null>(null);
  const [actionTarget, setActionTarget] = useState<ActionTarget | null>(null);
  const [actionBusy, setActionBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [deleteConfirm, setDeleteConfirm] = useState('');
  const [overrides, setOverrides] = useState<Record<string, AdminAccount | null>>({});
  const [rowError, setRowError] = useState<string | null>(null);
  const actionBusyRef = useRef(false);

  const stations = auth.stations;
  const invitationsList = invitations.data ?? [];

  // Drop optimistic overrides once the server snapshot reflects the change.
  useEffect(() => {
    const data = admins.data;
    if (!data) return;
    setOverrides((previous) => {
      const keys = Object.keys(previous);
      if (keys.length === 0) return previous;
      const server = new Map<string, AdminAccount>();
      for (const account of [...data.admins, ...data.blockedAdmins]) {
        server.set(account.id, account);
      }
      const next = { ...previous };
      let changed = false;
      for (const id of keys) {
        const override = next[id];
        if (override === null) {
          if (!server.has(id)) {
            delete next[id];
            changed = true;
          }
          continue;
        }
        const current = server.get(id);
        if (current && current.revision !== null && current.revision === override.revision) {
          delete next[id];
          changed = true;
        }
      }
      return changed ? next : previous;
    });
  }, [admins.data]);

  const combinedAccounts = useMemo(() => {
    const map = new Map<string, AdminAccount>();
    const data = admins.data;
    if (data) {
      for (const account of data.admins) map.set(account.id, account);
      for (const account of data.blockedAdmins) map.set(account.id, account);
    }
    for (const [id, override] of Object.entries(overrides)) {
      if (override === null) map.delete(id);
      else map.set(id, override);
    }
    return Array.from(map.values());
  }, [admins.data, overrides]);
  const accounts = combinedAccounts.filter((account) => !account.blocked);
  const blockedAccounts = combinedAccounts.filter((account) => account.blocked);
  const activeOwnerCount = accounts.filter((account) => account.role === 'owner').length;
  const editAccount = editAccountId
    ? combinedAccounts.find((account) => account.id === editAccountId && !account.blocked) ?? null
    : null;

  const stationName = (ref: StationRef): string => {
    const match = stations.find((station) => station.id === ref.id || station.slug === ref.slug);
    return match?.name ?? ref.name ?? ref.slug ?? 'Станция';
  };

  const reloadAll = () => {
    setRefreshToken((value) => value + 1);
    void admins.reload(true);
    void invitations.reload(true);
  };

  const openReset = (account: AdminAccount) => {
    setResetTarget(account);
    setResetLinks(null);
    setResetError(null);
    setResetBusy(false);
  };

  const confirmReset = async () => {
    if (!resetTarget || resetBusy) return;
    setResetBusy(true);
    setResetError(null);
    try {
      const links = await api.platform.accountResetPassword(resetTarget.id);
      setResetLinks(links);
      toast.notify('success', 'Ссылка для сброса пароля создана');
    } catch (caught) {
      setResetError(errorMessage(caught));
    } finally {
      setResetBusy(false);
    }
  };

  const openAction = (account: AdminAccount, action: AccountAction) => {
    setActionTarget({ account, action });
    setActionError(null);
    setDeleteConfirm('');
  };

  const closeAction = () => {
    if (actionBusy) return;
    setActionTarget(null);
    setActionError(null);
    setDeleteConfirm('');
  };

  const deleteMatches =
    actionTarget?.action === 'delete' &&
    deleteConfirm.trim() === actionTarget.account.username;

  const confirmAction = async () => {
    const target = actionTarget;
    if (!target || actionBusyRef.current) return;
    if (target.action === 'delete' && !deleteMatches) return;
    actionBusyRef.current = true;
    setActionBusy(true);
    setActionError(null);
    try {
      let updated: AdminAccount | null = null;
      if (target.action === 'block') {
        updated = await api.platform.accountBlock(target.account.id, target.account.revision);
      } else if (target.action === 'unblock') {
        updated = await api.platform.accountUnblock(target.account.id, target.account.revision);
      } else {
        await api.platform.accountDelete(target.account.id, target.account.revision);
      }
      setOverrides((previous) => ({
        ...previous,
        [target.account.id]: target.action === 'delete' ? null : updated,
      }));
      if (target.action === 'block') toast.notify('success', 'Доступ заблокирован');
      else if (target.action === 'unblock') toast.notify('success', 'Доступ разблокирован');
      else toast.notify('success', 'Аккаунт удалён');
      setEditAccountId((previous) => (previous === target.account.id ? null : previous));
      setResetTarget((previous) => (previous?.id === target.account.id ? null : previous));
      setActionTarget(null);
      setActionError(null);
      setDeleteConfirm('');
      void admins.reload(true);
    } catch (caught) {
      const message = accountActionErrorMessage(caught);
      setActionError(message);
      if (caught instanceof ApiError) {
        if (caught.status === 409 || caught.status === 404) {
          void admins.reload(true);
        }
        if (caught.code === 'revision_conflict') {
          const freshRaw =
            caught.detail && typeof caught.detail === 'object'
              ? (caught.detail as Record<string, unknown>).current
              : null;
          const fresh = normalizeAdminAccount(freshRaw);
          if (fresh) {
            setActionTarget({ account: fresh, action: target.action });
            setOverrides((previous) => ({ ...previous, [fresh.id]: fresh }));
          }
        }
      }
    } finally {
      actionBusyRef.current = false;
      setActionBusy(false);
    }
  };

  const revokeInvitation = async (invitation: InvitationState) => {
    setRowError(null);
    try {
      await api.platform.invitations.remove(invitation.id);
      toast.notify('success', 'Приглашение отозвано');
      reloadAll();
    } catch (caught) {
      setRowError(errorMessage(caught));
    }
  };

  const invitationStateLabel: Record<InvitationState['state'], string> = {
    pending: 'Ожидает',
    accepted: 'Принято',
    expired: 'Истекло',
    revoked: 'Отозвано',
  };

  return (
    <SettingsLayout
      activeTab="admins"
      subtitle="Доступы, приглашения и сброс паролей"
      actions={
        <Button variant="primary" icon={Plus} onClick={() => setInviteOpen(true)}>
          Пригласить
        </Button>
      }
    >
      <div className="tabs" role="tablist" aria-label="Администраторы и приглашения">
        <button
          type="button"
          role="tab"
          aria-selected={tab === 'admins'}
          className={`tab ${tab === 'admins' ? 'is-active' : ''}`.trim()}
          onClick={() => setTab('admins')}
        >
          Администраторы
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === 'invitations'}
          className={`tab ${tab === 'invitations' ? 'is-active' : ''}`.trim()}
          onClick={() => setTab('invitations')}
        >
          Приглашения{invitationsList.length > 0 ? ` (${invitationsList.length})` : ''}
        </button>
      </div>

      {rowError && (
        <p className="form-error" role="alert">
          {rowError}
        </p>
      )}

      {tab === 'admins' ? (
        <Panel>
          <div className="panel-head">
            <div>
              <h2 className="panel-title">Учётные записи</h2>
              <p className="panel-subtitle">Владелец платформы и приглашённые администраторы</p>
            </div>
            <Button
              variant="ghost"
              size="sm"
              icon={RefreshCw}
              onClick={() => void admins.reload()}
              loading={admins.loading && !admins.data}
            >
              Обновить
            </Button>
          </div>
          {admins.loading && !admins.data ? (
            <LoadingState label="Загружаем администраторов…" rows={3} />
          ) : admins.error && !admins.data ? (
            <ErrorState message={admins.error} onRetry={() => void admins.reload()} />
          ) : (
            <>
              <p className="admin-accounts-summary">
                Активных: {accounts.length} · Заблокировано: {blockedAccounts.length}
              </p>
              {accounts.length === 0 ? (
                <EmptyState
                  title="Нет активных администраторов"
                  description="Пригласите администратора или разблокируйте существующий аккаунт."
                />
              ) : (
                <ul className="admins-list">
                  {accounts.map((account) => {
                    const isOwner = account.role === 'owner';
                    const isLastOwner =
                      account.isLastOwner || (isOwner && activeOwnerCount <= 1);
                    const stationNames =
                      isOwner && stations.length > 0
                        ? stations.map((station) => station.name)
                        : account.stations.map(stationName);
                    const visibleNames = stationNames.slice(0, 2);
                    const rest = stationNames.slice(2);
                    const menuItems = [
                      {
                        label: 'Изменить доступ',
                        icon: ShieldCheck,
                        disabled: isOwner,
                        hint: isOwner ? 'Владелец управляет всеми станциями' : undefined,
                        onSelect: () => setEditAccountId(account.id),
                      },
                      {
                        label: 'Сбросить пароль',
                        icon: KeyRound,
                        disabled: isOwner,
                        hint: isOwner ? 'Пароль владельца меняется в меню аккаунта' : undefined,
                        onSelect: () => openReset(account),
                      },
                      {
                        label: 'Заблокировать доступ',
                        icon: Ban,
                        danger: true,
                        separatorBefore: true,
                        disabled: isLastOwner,
                        hint: isLastOwner
                          ? 'Нельзя заблокировать последнего владельца'
                          : undefined,
                        onSelect: () => openAction(account, 'block'),
                      },
                      {
                        label: 'Удалить аккаунт',
                        icon: Trash2,
                        danger: true,
                        disabled: isLastOwner,
                        hint: isLastOwner
                          ? 'Нельзя удалить последнего владельца'
                          : undefined,
                        onSelect: () => openAction(account, 'delete'),
                      },
                    ];
                    return (
                      <li key={account.id} className="admin-row">
                        <div className="admin-row__main">
                          <span className="admin-row__avatar" aria-hidden="true">
                            {account.username.slice(0, 1).toUpperCase()}
                          </span>
                          <div className="admin-row__text">
                            <div className="admin-row__title-line">
                              <span className="admin-row__login">{account.username}</span>
                              <span className={`chip ${isOwner ? 'chip--accent' : 'chip--neutral'}`}>
                                {isOwner ? 'Владелец' : 'Администратор'}
                              </span>
                              {account.canCreate && (
                                <span className="admin-row__note">Может создавать радио</span>
                              )}
                            </div>
                            <div className="admin-row__stations">
                              {isOwner && stations.length > 0
                                ? `Все станции (${stations.length})`
                                : visibleNames.length > 0
                                  ? visibleNames.join(', ')
                                  : 'Станции не назначены'}
                              {rest.length > 0 && (
                                <details className="admin-row__more">
                                  <summary>+{rest.length}</summary>
                                  <span className="admin-row__more-list">{rest.join(', ')}</span>
                                </details>
                              )}
                            </div>
                          </div>
                          <MenuButton
                            label={`Действия с администратором ${account.username}`}
                            items={menuItems}
                          />
                        </div>
                      </li>
                    );
                  })}
                </ul>
              )}
              {blockedAccounts.length > 0 && (
                <details className="admins-blocked">
                  <summary>Заблокированные ({blockedAccounts.length})</summary>
                  <ul className="admins-blocked__list">
                    {blockedAccounts.map((account) => {
                      const isOwner = account.role === 'owner';
                      const stationNames =
                        isOwner && stations.length > 0
                          ? stations.map((station) => station.name)
                          : account.stations.map(stationName);
                      const visibleNames = stationNames.slice(0, 2);
                      const rest = stationNames.slice(2);
                      return (
                        <li key={account.id} className="admin-row admin-row--blocked">
                          <div className="admin-row__main">
                            <span className="admin-row__avatar" aria-hidden="true">
                              {account.username.slice(0, 1).toUpperCase()}
                            </span>
                            <div className="admin-row__text">
                              <div className="admin-row__title-line">
                                <span className="admin-row__login">{account.username}</span>
                                <span className="chip chip--danger">Заблокирован</span>
                                <span className={`chip ${isOwner ? 'chip--accent' : 'chip--neutral'}`}>
                                  {isOwner ? 'Владелец' : 'Администратор'}
                                </span>
                                {account.canCreate && (
                                  <span className="admin-row__note">Может создавать радио</span>
                                )}
                              </div>
                              <div className="admin-row__stations">
                                {isOwner && stations.length > 0
                                  ? `Все станции (${stations.length})`
                                  : visibleNames.length > 0
                                    ? visibleNames.join(', ')
                                    : 'Станции не назначены'}
                                {rest.length > 0 && (
                                  <details className="admin-row__more">
                                    <summary>+{rest.length}</summary>
                                    <span className="admin-row__more-list">{rest.join(', ')}</span>
                                  </details>
                                )}
                                {account.blockedAt && (
                                  <span> · Заблокирован: {formatDateTime(account.blockedAt)}</span>
                                )}
                              </div>
                            </div>
                            <div className="admin-row__actions">
                              <Button
                                variant="secondary"
                                size="sm"
                                icon={UserCheck}
                                onClick={() => openAction(account, 'unblock')}
                              >
                                Разблокировать доступ
                              </Button>
                              <Button
                                variant="danger"
                                size="sm"
                                icon={Trash2}
                                onClick={() => openAction(account, 'delete')}
                              >
                                Удалить аккаунт
                              </Button>
                            </div>
                          </div>
                        </li>
                      );
                    })}
                  </ul>
                </details>
              )}
            </>
          )}
        </Panel>
      ) : (
        <Panel>
          <div className="panel-head">
            <div>
              <h2 className="panel-title">Приглашения</h2>
              <p className="panel-subtitle">Одноразовые ссылки со сроком действия</p>
            </div>
            <Button
              variant="ghost"
              size="sm"
              icon={RefreshCw}
              onClick={() => void invitations.reload()}
              loading={invitations.loading && !invitations.data}
            >
              Обновить
            </Button>
          </div>
          {invitations.loading && !invitations.data ? (
            <LoadingState label="Загружаем приглашения…" rows={2} />
          ) : invitations.error && !invitations.data ? (
            <ErrorState message={invitations.error} onRetry={() => void invitations.reload()} />
          ) : invitationsList.length === 0 ? (
            <EmptyState compact title="Приглашений нет" description="Создайте приглашение кнопкой «Пригласить»." />
          ) : (
            <ul className="admins-list">
              {invitationsList.map((invitation) => (
                <li key={invitation.id} className="admin-row invitation-row">
                  <div className="admin-row__main">
                    <div className="admin-row__text">
                      <div className="admin-row__title-line">
                        <span className="admin-row__login">
                          {invitation.stations.length > 0
                            ? invitation.stations.map(stationName).join(', ')
                            : 'Без станций'}
                        </span>
                        <span className={`chip invitation-state invitation-state--${invitation.state}`}>
                          {invitationStateLabel[invitation.state]}
                        </span>
                        {invitation.canCreate && (
                          <span className="admin-row__note">Может создавать радио</span>
                        )}
                      </div>
                      <div className="admin-row__stations">
                        {invitation.createdAt ? `Создано: ${formatDateTime(invitation.createdAt)}` : ''}
                        {invitation.expiresAt
                          ? ` · Действует до: ${formatDateTime(invitation.expiresAt)}`
                          : ''}
                      </div>
                    </div>
                    {invitation.state === 'pending' && (
                      <Button
                        variant="ghost"
                        size="sm"
                        onClick={() => void revokeInvitation(invitation)}
                      >
                        Отозвать
                      </Button>
                    )}
                  </div>
                </li>
              ))}
            </ul>
          )}
        </Panel>
      )}

      <InviteDialog
        open={inviteOpen}
        stations={stations}
        onClose={() => setInviteOpen(false)}
        onCreated={reloadAll}
      />

      <EditAccessDialog
        account={editAccount}
        stations={stations}
        onClose={() => setEditAccountId(null)}
        onSaved={reloadAll}
        refreshAdmins={() => admins.reload(true)}
      />

      <Modal
        open={resetTarget !== null}
        onClose={() => (resetBusy ? undefined : setResetTarget(null))}
        title="Сбросить пароль администратора?"
        description={
          resetLinks
            ? 'Одноразовая ссылка действует 1 час. Текущий пароль нигде не показывается.'
            : `Будет создана одноразовая ссылка для смены пароля ${resetTarget?.username ?? ''}. Старый пароль не показывается.`
        }
        size="md"
        footer={
          resetLinks ? (
            <Button variant="primary" onClick={() => setResetTarget(null)}>
              Готово
            </Button>
          ) : (
            <>
              <Button variant="ghost" onClick={() => setResetTarget(null)} disabled={resetBusy}>
                Отмена
              </Button>
              <Button variant="primary" onClick={() => void confirmReset()} loading={resetBusy}>
                Создать ссылку
              </Button>
            </>
          )
        }
      >
        {resetLinks ? (
          <div className="form-grid">
            <ShareLinksView links={resetLinks} token={resetLinks.token} kind="reset" />
            {resetLinks.expiresAt && (
              <p className="panel-note">Действует до: {formatDateTime(resetLinks.expiresAt)}</p>
            )}
          </div>
        ) : (
          <div className="form-grid">
            <p className="panel-note">
              Пользователь получит одноразовую ссылку для установки нового пароля. Существующие
              сессии будут инвалидированы после смены пароля.
            </p>
            {resetError && (
              <p className="form-error" role="alert">
                {resetError}
              </p>
            )}
          </div>
        )}
      </Modal>

      <Modal
        open={actionTarget?.action === 'block' || actionTarget?.action === 'unblock'}
        onClose={closeAction}
        title={
          actionTarget?.action === 'unblock'
            ? 'Разблокировать доступ?'
            : 'Заблокировать доступ?'
        }
        size="sm"
        footer={
          <>
            <Button variant="ghost" onClick={closeAction} disabled={actionBusy}>
              Отмена
            </Button>
            <Button
              variant={actionTarget?.action === 'block' ? 'danger' : 'primary'}
              onClick={() => void confirmAction()}
              loading={actionBusy}
            >
              {actionTarget?.action === 'unblock'
                ? 'Разблокировать доступ'
                : 'Заблокировать доступ'}
            </Button>
          </>
        }
      >
        <div className="form-grid">
          {actionTarget?.action === 'unblock' ? (
            <p className="confirm-text">
              Пользователь <strong>{actionTarget.account.username}</strong> снова сможет войти.
              Старые сессии и ссылки сброса пароля не восстановятся, сохранённые назначения
              продолжат действовать. Станции, музыка и эфир не изменятся.
            </p>
          ) : actionTarget ? (
            <p className="confirm-text">
              Пользователь <strong>{actionTarget.account.username}</strong> потеряет вход и все
              активные сессии. Назначения и права сохранятся и снова заработают после
              разблокировки. Станции, музыка и эфир не изменятся.
            </p>
          ) : null}
          {actionError && (
            <p className="form-error" role="alert">
              {actionError}
            </p>
          )}
        </div>
      </Modal>

      <Modal
        open={actionTarget?.action === 'delete'}
        onClose={closeAction}
        title="Удалить аккаунт?"
        size="sm"
        footer={
          <>
            <Button variant="ghost" onClick={closeAction} disabled={actionBusy}>
              Отмена
            </Button>
            <Button
              variant="danger"
              onClick={() => void confirmAction()}
              disabled={!deleteMatches || actionBusy}
              loading={actionBusy}
            >
              Удалить аккаунт
            </Button>
          </>
        }
      >
        {actionTarget && (
          <div className="form-grid">
            <p className="confirm-text">
              Аккаунт <strong>{actionTarget.account.username}</strong> будет удалён навсегда:
              логин освободится для нового приглашения, учётные данные, сессии, reset-токены и
              назначения удалятся. Технический аудит сохранится. Станции, музыка и эфир не
              изменятся.
            </p>
            <label className="field">
              <span className="field__label">Логин для подтверждения</span>
              <input
                className="input"
                value={deleteConfirm}
                onChange={(event) => setDeleteConfirm(event.target.value)}
                placeholder={actionTarget.account.username}
                aria-label="Логин для подтверждения"
                autoComplete="off"
                disabled={actionBusy}
              />
            </label>
            {deleteConfirm.trim().length > 0 && !deleteMatches && (
              <p className="form-error">Логин не совпадает</p>
            )}
            {actionError && (
              <p className="form-error" role="alert">
                {actionError}
              </p>
            )}
          </div>
        )}
      </Modal>
    </SettingsLayout>
  );
}
