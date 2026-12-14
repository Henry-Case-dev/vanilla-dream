import { useState } from 'react';
import type { FormEvent } from 'react';
import { Link, Navigate, useLocation } from 'react-router-dom';
import { Logo } from '../components/Logo';
import { Button, TextField } from '../components/ui';
import { useAuth } from '../lib/auth';
import { errorMessage } from '../lib/api';

export function LoginPage() {
  const { state, bootError, login, refresh } = useAuth();
  const location = useLocation();
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const from = (location.state as { from?: string } | null)?.from;
  const safeFrom =
    from && /^\/admin(?:\/|$)/.test(from) && !from.startsWith('/admin/login') && from !== '/admin'
      ? from
      : null;
  const target = safeFrom ?? '/admin';

  // Уже валидная сессия: не показываем форму и сразу уходим в панель.
  if (state === 'authenticated') {
    return <Navigate to={target} replace />;
  }

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!username.trim()) {
      setError('Введите логин');
      return;
    }
    if (!password) {
      setError('Введите пароль');
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await login(username.trim(), password);
    } catch (caught) {
      setError(errorMessage(caught));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="login">
      <div className="login__card">
        <div className="login__brand">
          <Logo />
        </div>
        <h1 className="login__title">Панель управления</h1>
        <p className="login__subtitle">Войдите, чтобы управлять доступными радиостанциями.</p>

        {bootError && (
          <div className="login__boot-error" role="status">
            <p>{bootError}</p>
            <Button variant="secondary" size="sm" onClick={() => void refresh()}>
              Проверить снова
            </Button>
          </div>
        )}

        <form className="login__form" onSubmit={(event) => void submit(event)} noValidate>
          <TextField
            label="Логин"
            autoComplete="username"
            value={username}
            onChange={(event) => setUsername(event.target.value)}
            placeholder="Ваш логин"
            autoFocus
          />
          <TextField
            label="Пароль"
            type="password"
            autoComplete="current-password"
            value={password}
            onChange={(event) => setPassword(event.target.value)}
            placeholder="Пароль"
            error={error}
          />
          <Button type="submit" variant="primary" block loading={busy}>
            Войти
          </Button>
        </form>

        <p className="login__hint">
          Нет аккаунта? Владелец может прислать одноразовую ссылку-приглашение.
        </p>

        <Link to="/" className="login__back">
          ← Публичный плеер
        </Link>
      </div>
      <p className="login__foot">
        Vanilla Dream Radio · <span>круглосуточный эфир</span>
      </p>
    </div>
  );
}
