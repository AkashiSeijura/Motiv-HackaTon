import React, { useCallback, useEffect, useRef, useState } from 'react';
import { getProfile, createPaymentLink, getPayment, withToken } from '../stand';

const PRESETS = [100, 300, 500, 1000];
const money = (x) => Number(x).toLocaleString('ru-RU', { minimumFractionDigits: 0, maximumFractionDigits: 2 });

// Пополнение баланса: сумма → ссылка на оплату → оплачивает человек на странице оплаты → баланс обновляется.
// Приложение само запрашивает ссылку (POST /payment/link); агент может прислать такую же кнопку { kind: 'topup', amount }.
// Суммарный лимит пополнения на аккаунт задаёт стенд (payment_limit в профиле).
export default function TopUpSheet({ amount: initial, onDone, onClose }) {
  const [amount, setAmount] = useState(initial ? String(initial).replace('.', ',') : '');
  const [limit, setLimit] = useState(null);
  const [link, setLink] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const pending = useRef(false);
  const active = useRef(true);

  useEffect(() => {
    active.current = true;
    return () => { active.current = false; };
  }, []);

  useEffect(() => { getProfile().then((p) => setLimit(p.payment_limit)).catch(() => {}); }, []);

  const value = Number(String(amount).replace(',', '.'));
  const valid = Number.isFinite(value) && value >= 1 && Math.abs(value * 100 - Math.round(value * 100)) < 1e-6;

  const create = async () => {
    if (!valid || pending.current || !active.current) return;
    pending.current = true;
    setError('');
    setBusy(true);
    try {
      const result = await createPaymentLink(Math.round(value * 100) / 100);
      if (!result.payment_id || !result.url) throw new Error('Стенд не вернул ссылку на оплату. Повторите попытку.');
      if (active.current) setLink(result);
    } catch (e) {
      if (active.current) setError(e.message);
    } finally {
      pending.current = false;
      if (active.current) setBusy(false);
    }
  };

  const checkPayment = useCallback(async () => {
    if (!link || pending.current || !active.current) return;
    pending.current = true;
    setBusy(true);
    setError('');
    let paid = null;
    try {
      const result = await getPayment(link.payment_id);
      if (!active.current) return;
      if (result.status === 'paid') paid = result;
      else if (result.status === 'expired') {
        setLink(null);
        setError('Срок ссылки истёк. Создайте новую ссылку на оплату.');
      } else {
        setError(result.status === 'pending'
          ? 'Платёж пока не подтверждён. Завершите оплату и проверьте ещё раз.'
          : 'Не удалось определить статус платежа. Повторите проверку.');
      }
    } catch (e) {
      if (active.current) setError(e.message);
    } finally {
      pending.current = false;
      if (active.current) setBusy(false);
    }
    if (paid && active.current) {
      active.current = false;
      onDone(paid);
    }
  }, [link, onDone]);

  useEffect(() => {
    if (!link) return undefined;
    const onReturn = () => { if (document.visibilityState === 'visible') checkPayment(); };
    window.addEventListener('focus', onReturn);
    document.addEventListener('visibilitychange', onReturn);
    return () => {
      window.removeEventListener('focus', onReturn);
      document.removeEventListener('visibilitychange', onReturn);
    };
  }, [link, checkPayment]);

  const close = () => { active.current = false; onClose(); };

  return (
    <div className="sheet-backdrop" onClick={close}>
      <div className="sheet" onClick={(e) => e.stopPropagation()}>
        {!link ? (
          <>
            <div className="sheet-tt">Пополнить баланс</div>
            <div className="presets">
              {PRESETS.map((p) => (
                <button key={p} type="button" className="btn-ghost" onClick={() => setAmount(String(p))}>{p} ₽</button>
              ))}
            </div>
            <input className="code-input" style={{ letterSpacing: 0 }} value={amount} autoFocus inputMode="decimal"
              placeholder="Сумма, ₽" onChange={(e) => setAmount(e.target.value.replace(/[^\d.,]/g, ''))}
              onKeyDown={(e) => e.key === 'Enter' && valid && !busy && create()} />
            {limit && (
              <div className="sheet-note">
                Лимит пополнения на аккаунт — {money(limit.limit_rub)} ₽, осталось {money(limit.left_rub)} ₽.
              </div>
            )}
            {error && <div className="form-err">{error}</div>}
            <div className="sheet-btns">
              <button className="btn-fill" disabled={!valid || busy} onClick={create}>
                {busy ? 'Готовим ссылку…' : 'Продолжить'}
              </button>
              <button className="btn-ghost" onClick={close}>Отмена</button>
            </div>
          </>
        ) : (
          <>
            <div className="sheet-tt">Оплата {money(link.amount_rub)} ₽</div>
            <div className="sheet-note">
              Откройте страницу оплаты, завершите платёж и вернитесь в приложение.
            </div>
            <a className="btn-fill btn-block" style={{ textAlign: 'center', textDecoration: 'none' }}
              href={withToken(link.url)} target="_blank" rel="noopener noreferrer">Перейти к оплате</a>
            {error && <div className="form-err" role="alert">{error}</div>}
            <div className="sheet-btns">
              <button className="btn-ghost" style={{ flex: 1 }} disabled={busy} onClick={checkPayment}>
                {busy ? 'Проверяем платёж…' : 'Проверить оплату'}
              </button>
              <button className="btn-ghost" onClick={close}>Закрыть</button>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
