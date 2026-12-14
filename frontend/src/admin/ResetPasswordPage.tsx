import { useEffect, useRef, useState } from 'react';
import type { FormEvent } from 'react';
import { Link, useParams } from 'react-router-dom';
import { Logo } from '../components/Logo';
import { Button, Spinner, TextField } from '../components/ui';
import { api, ApiError, errorMessage } from '../lib/api';

export function ResetPasswordPage() {
  const { token = '' } = useParams<{ token: string }>();
  const mounted = useRef(true);

  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [invalid, setInvalid] = useState<string | null>(null);
  const [username, setUsername] = useState<string | null>(null);
  const [password, setPassword] = useState('');
  const [confirm, setConfirm] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState(false);
  const [loadSeq, setLoadSeq] = useState(0);
  const busyRef = useRef(false);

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
      setInvalid('Ссылка для сброса недействительна. Запросите новую у владельца.');
      setLoading(false);
      return;
    }
    api.passwordReset
      .get(token)
      .then((result) => {
        if (!active) return;
        if (!result.valid) {
          setInvalid('Ссылка для сброса недействительна или уже использована. Запросите новую у владельца.');
          return;
        }
        if (result.username) setUsername(result.username);
      })
      .catch((caught) => {
        if (!active) return;
        if (caught instanceof ApiError && [400, 403, 404, 410].includes(caught.status)) {
          setInvalid('Ссылка для сброса недействительна или истекла. Запросите новую у владельца.');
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

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (busyRef.current) return;
    setError(null);
    if (password.length < 8) {
      setError('Пароль должен содержать минимум 8 символов');
      return;
    }
    if (password !== confirm) {
      setError('Пароль и подтверждение не совпадают');
      return;
    }
    busyRef.current = true;
    setBusy(true);
    try {
      await api.passwordReset.submit(token, password);
      if (!mounted.current) return;
      setDone(true);
    } catch (caught) {
      if (!mounted.current) return;
      if (caught instanceof ApiError && [400, 403, 404, 410].includes(caught.status)) {
        const code = caught.code.toLowerCase();
        if (caught.status === 404 || caught.status === 410 || code.includes('expired') || code.includes('used') || code.includes('revoked') || code.includes('invalid')) {
          setInvalid('Ссылка для сброса недействительна или уже использована. Запросите новую у владельца.');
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
        <h1 className="login__title">Сброс пароля</h1>
        <p className="login__hint">
          <Spinner size={15} /> Проверяем ссылку…
        </p>
      </>,
    );
  }

  if (loadError) {
    return card(
      <>
        <h1 className="login__title">Сброс пароля</h1>
        <div className="login__boot-error" role="alert">
          <p>{loadError}</p>
          <Button variant="secondary" size="sm" onClick={() => setLoadSeq((value) => value + 1)}>
            Повторить
          </Button>
        </div>
      </>,
    );
  }

  if (invalid) {
    return card(
      <>
        <h1 className="login__title">Ссылка недействительна</h1>
        <p className="login__subtitle">{invalid}</p>
        <Link to="/admin" className="login__back">
          К панели управления
        </Link>
      </>,
    );
  }

  if (done) {
    return card(
      <>
        <h1 className="login__title">Пароль изменён</h1>
        <p className="login__subtitle">Теперь войдите с новым паролем. Старые сессии завершены.</p>
        <Link to="/admin" className="btn btn--primary btn--md" style={{ marginTop: 18 }}>
          <span className="btn__label">Войти</span>
        </Link>
      </>,
    );
  }

  return card(
    <>
      <h1 className="login__title">Сброс пароля</h1>
      {username && <p className="login__subtitle">Аккаунт: {username}</p>}
      <form className="login__form" onSubmit={(event) => void submit(event)} noValidate>
        <TextField
          label="Новый пароль"
          type="password"
          autoComplete="new-password"
          value={password}
          onChange={(event) => setPassword(event.target.value)}
          placeholder="Минимум 8 символов"
          disabled={busy}
          autoFocus
        />
        <TextField
          label="Повторите новый пароль"
          type="password"
          autoComplete="new-password"
          value={confirm}
          onChange={(event) => setConfirm(event.target.value)}
          error={error}
          disabled={busy}
        />
        <Button type="submit" variant="primary" block loading={busy}>
          Сохранить пароль
        </Button>
      </form>
      <Link to="/" className="login__back">
        ← Публичный плеер
      </Link>
    </>,
  );
}
