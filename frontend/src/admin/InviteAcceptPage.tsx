import { useEffect, useRef, useState } from 'react';
import type { FormEvent } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { Logo } from '../components/Logo';
import { Button, Spinner, TextField } from '../components/ui';
import { useAuth } from '../lib/auth';
import { api, ApiError, errorMessage } from '../lib/api';
import { primeAccountOnboarding } from '../lib/onboarding';
import { safeErrorText } from '../lib/error-text';
import type { InviteDetails } from '../lib/types';

interface SessionFailure {
  kind: 'network' | 'unauthenticated';
  message: string;
}

function invalidReason(code: string, status: number): string {
  const normalized = code.toLowerCase();
  if (normalized.includes('expired')) {
    return 'Срок действия приглашения истёк. Запросите новое приглашение у владельца.';
  }
  if (normalized.includes('revoked')) {
    return 'Приглашение отозвано. Запросите новое приглашение у владельца.';
  }
  if (normalized.includes('used') || normalized.includes('accepted')) {
    return 'Приглашение уже использовано. Войдите в аккаунт или запросите новое приглашение.';
  }
  if (status === 404 || status === 410) {
    return 'Приглашение недействительно. Запросите новое приглашение у владельца.';
  }
  return 'Приглашение недействительно. Запросите новое приглашение у владельца.';
}

export function InviteAcceptPage() {
  const { token = '' } = useParams<{ token: string }>();
  const navigate = useNavigate();
  const auth = useAuth();
  const mounted = useRef(true);

  const [details, setDetails] = useState<InviteDetails | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [invalid, setInvalid] = useState<string | null>(null);
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [confirm, setConfirm] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [usernameError, setUsernameError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [accepted, setAccepted] = useState(false);
  const [sessionError, setSessionError] = useState<SessionFailure | null>(null);
  const busyRef = useRef(false);
  const [loadSeq, setLoadSeq] = useState(0);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setLoadError(null);
    setInvalid(null);
    if (!token) {
      setInvalid('Ссылка недействительна. Запросите новое приглашение у владельца.');
      setLoading(false);
      return;
    }
    api.invitations
      .get(token)
      .then((result) => {
        if (!active) return;
        if (!result.valid) {
          setInvalid(invalidReason('', 404));
        } else {
          setDetails(result);
          if (result.username) setUsername(result.username);
        }
      })
      .catch((caught) => {
        if (!active) return;
        if (caught instanceof ApiError) {
          if (caught.status === 404 || caught.status === 410 || caught.status === 400 || caught.status === 403) {
            setInvalid(invalidReason(caught.code, caught.status));
          } else {
            setLoadError(errorMessage(caught));
          }
        } else {
          setLoadError(errorMessage(caught));
        }
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [token, loadSeq]);

  const confirmVerifiedSession = async (): Promise<boolean> => {
    setSessionError(null);
    let verified: Awaited<ReturnType<typeof auth.refresh>> = null;
    let transportFailed = false;
    try {
      verified = await auth.refresh();
    } catch {
      transportFailed = true;
    }
    if (!mounted.current) return false;
    if (transportFailed || !verified) {
      setSessionError({
        kind: 'network',
        message: 'Аккаунт создан. Не удалось проверить сессию — проверьте подключение.',
      });
      return false;
    }
    if (!verified.authenticated || !verified.user) {
      setSessionError({
        kind: 'unauthenticated',
        message: 'Аккаунт создан, но сессия не открылась. Войдите с новым логином.',
      });
      return false;
    }
    const canCreate = verified.user.role !== 'owner' && verified.user.canCreate;
    if (verified.stations.length === 0 && canCreate) {
      primeAccountOnboarding(verified.user.id);
    }
    navigate('/admin', { replace: true });
    return true;
  };

  const retrySession = async () => {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy(true);
    try {
      await confirmVerifiedSession();
    } finally {
      busyRef.current = false;
      if (mounted.current) setBusy(false);
    }
  };

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (busyRef.current || accepted) return;
    setError(null);
    setUsernameError(null);
    const login = username.trim();
    if (!login) {
      setUsernameError('Введите логин');
      return;
    }
    if (!/^[A-Za-z0-9][A-Za-z0-9._-]{2,31}$/.test(login)) {
      setUsernameError('Логин: 3–32 символа, латинские буквы, цифры, точка, дефис или подчёркивание');
      return;
    }
    if (password.length < 8) {
      setError('Минимум 8 символов');
      return;
    }
    if (password !== confirm) {
      setError('Пароли не совпадают');
      return;
    }
    busyRef.current = true;
    setBusy(true);
    try {
      await api.invitations.accept(token, login, password);
      if (!mounted.current) return;
      setAccepted(true);
      await confirmVerifiedSession();
    } catch (caught) {
      if (!mounted.current) return;
      if (caught instanceof ApiError) {
        const code = caught.code.toLowerCase();
        if (code === 'username_taken') {
          setUsernameError('Этот логин уже занят');
          return;
        }
        if (code === 'invalid_username') {
          setUsernameError(safeErrorText(caught.message) ?? 'Недопустимый логин');
          return;
        }
        if (
          caught.status === 404 ||
          caught.status === 410 ||
          code.includes('invitation_invalid') ||
          code.includes('expired') ||
          code.includes('revoked') ||
          code.includes('used')
        ) {
          setInvalid(invalidReason(code, caught.status));
          return;
        }
      }
      setError(errorMessage(caught));
    } finally {
      busyRef.current = false;
      if (mounted.current) setBusy(false);
    }
  };

  const card = (children: React.ReactNode) => (
    <div className="login">
      <div className="login__card login__card--invite">
        <div className="login__brand">
          <Logo />
        </div>
        {children}
      </div>
      <p className="login__foot">Vanilla Dream Radio</p>
    </div>
  );

  if (loading) {
    return card(
      <>
        <h1 className="login__title">Приглашение в Vanilla Dream Radio</h1>
        <p className="login__hint">
          <Spinner size={15} /> Проверяем приглашение…
        </p>
      </>,
    );
  }

  if (loadError) {
    return card(
      <>
        <h1 className="login__title">Приглашение в Vanilla Dream Radio</h1>
        <div className="login__boot-error" role="alert">
          <p>{loadError}</p>
          <Button variant="secondary" size="sm" onClick={() => setLoadSeq((value) => value + 1)}>
            Повторить
          </Button>
        </div>
        <Link to="/" className="login__back">
          ← Публичный плеер
        </Link>
      </>,
    );
  }

  if (invalid || !details) {
    return card(
      <>
        <h1 className="login__title">Приглашение недействительно</h1>
        <p className="login__subtitle">
          {invalid ?? 'Ссылка недействительна или устарела. Запросите новое приглашение у владельца.'}
        </p>
        <Link to="/" className="login__back">
          ← Публичный плеер
        </Link>
      </>,
    );
  }

  if (accepted && sessionError) {
    return card(
      <>
        <h1 className="login__title">Не удалось открыть панель</h1>
        <div className="login__boot-error" role="alert">
          <p>{sessionError.message}</p>
          {sessionError.kind === 'network' ? (
            <Button variant="secondary" size="sm" loading={busy} onClick={() => void retrySession()}>
              Повторить проверку
            </Button>
          ) : (
            <Link to="/admin/login" className="btn btn--primary btn--sm">
              <span className="btn__label">Войти</span>
            </Link>
          )}
        </div>
        <Link to="/" className="login__back">
          ← Публичный плеер
        </Link>
      </>,
    );
  }

  return card(
    <>
      <h1 className="login__title">Приглашение в Vanilla Dream Radio</h1>
      <p className="login__subtitle">Создайте личный аккаунт администратора.</p>

      <div className="invite-rights">
        {details.stations.length > 0 ? (
          <>
            <p className="panel-note">
              Доступные станции: {details.stations.map((station) => station.name).join(', ')}
            </p>
            {details.canCreate && (
              <p className="panel-note">Можно создавать свои радиостанции</p>
            )}
          </>
        ) : details.canCreate ? (
          <p className="panel-note">Создайте аккаунт, чтобы запустить собственное радио.</p>
        ) : (
          <p className="panel-note">Станции назначит владелец.</p>
        )}
        {details.expiresAt && (
          <p className="panel-note">
            Приглашение действует до {new Date(details.expiresAt).toLocaleString('ru-RU')}
          </p>
        )}
      </div>

      <form className="login__form" onSubmit={(event) => void submit(event)} noValidate>
        <TextField
          label="Логин"
          autoComplete="username"
          value={username}
          onChange={(event) => setUsername(event.target.value)}
          placeholder="Ваш логин"
          error={usernameError}
          disabled={busy}
          autoFocus
        />
        <TextField
          label="Пароль"
          type="password"
          autoComplete="new-password"
          value={password}
          onChange={(event) => setPassword(event.target.value)}
          placeholder="Минимум 8 символов"
          disabled={busy}
        />
        <TextField
          label="Подтверждение пароля"
          type="password"
          autoComplete="new-password"
          value={confirm}
          onChange={(event) => setConfirm(event.target.value)}
          error={error}
          disabled={busy}
        />
        <Button type="submit" variant="primary" block loading={busy}>
          Создать аккаунт
        </Button>
      </form>
      <Link to="/" className="login__back">
        ← Публичный плеер
      </Link>
    </>,
  );
}
