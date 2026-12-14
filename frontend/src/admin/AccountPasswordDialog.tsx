import { useEffect, useRef, useState } from 'react';
import { Button, Spinner, TextField } from '../components/ui';
import { Modal } from '../components/Modal';
import { useToast } from '../components/Toasts';
import { api, errorMessage } from '../lib/api';

export function AccountPasswordDialog({
  open,
  onClose,
}: {
  open: boolean;
  onClose: () => void;
}) {
  const toast = useToast();
  const [current, setCurrent] = useState('');
  const [next, setNext] = useState('');
  const [confirm, setConfirm] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const busyRef = useRef(false);

  useEffect(() => {
    if (!open) {
      setCurrent('');
      setNext('');
      setConfirm('');
      setError(null);
      setBusy(false);
      busyRef.current = false;
    }
  }, [open]);

  const submit = async () => {
    if (busyRef.current) return;
    setError(null);
    if (!current) {
      setError('Введите текущий пароль');
      return;
    }
    if (next.length < 8) {
      setError('Новый пароль должен содержать минимум 8 символов');
      return;
    }
    if (next !== confirm) {
      setError('Новый пароль и подтверждение не совпадают');
      return;
    }
    busyRef.current = true;
    setBusy(true);
    try {
      await api.auth.changePassword(current, next);
      toast.notify('success', 'Пароль изменён');
      onClose();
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
      title="Смена пароля"
      description="Минимум 8 символов. Пароль хранится только в виде хеша на сервере."
      size="sm"
      footer={
        <>
          <Button variant="ghost" onClick={onClose} disabled={busy}>
            Отмена
          </Button>
          <Button variant="primary" onClick={() => void submit()} loading={busy}>
            Сменить пароль
          </Button>
        </>
      }
    >
      <div className="form-grid">
        <TextField
          label="Текущий пароль"
          type="password"
          autoComplete="current-password"
          value={current}
          onChange={(event) => setCurrent(event.target.value)}
          disabled={busy}
        />
        <TextField
          label="Новый пароль"
          type="password"
          autoComplete="new-password"
          value={next}
          onChange={(event) => setNext(event.target.value)}
          hint="Минимум 8 символов"
          disabled={busy}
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
      </div>
      {busy && (
        <p className="muted inline-loading">
          <Spinner size={14} /> Сохраняем…
        </p>
      )}
    </Modal>
  );
}
