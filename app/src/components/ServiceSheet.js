import React, { useEffect, useRef, useState } from 'react';
import { getProfile, checkService, confirmService, phoneUrl } from '../stand';

// Подтверждение действия с услугой: цена и условия → нажатие абонента → SMS-код → готово.
// Это единственное место, где приложение меняет услуги на стенде. Агент сюда не ходит:
// он только присылает кнопку { kind: 'service', service_id, action }.
export default function ServiceSheet({ button, onDone, onClose }) {
  const [step, setStep] = useState('loading'); // loading | confirm | sending | code | confirming
  const [item, setItem] = useState(null);
  const [action, setAction] = useState(button.action);
  const [query, setQuery] = useState(null);
  const [code, setCode] = useState('');
  const [error, setError] = useState('');
  const pending = useRef(false);
  const active = useRef(true);

  useEffect(() => {
    active.current = true;
    return () => { active.current = false; };
  }, []);

  useEffect(() => {
    let cancelled = false;
    getProfile()
      .then((p) => {
        if (cancelled || !active.current) return;
        const it = (p.available_services || []).find((s) => Number(s.id) === Number(button.service_id));
        const nextAction = button.action === 'auto' ? (it?.is_active ? 'deactivate' : 'activate') : button.action;
        if (!it) {
          setError('Эта услуга не подключается и не отключается самостоятельно.');
        } else if (!['activate', 'deactivate'].includes(nextAction) || !it[`can_${nextAction}`]) {
          setError('Это действие с услугой сейчас недоступно.');
        } else {
          setItem(it);
          setAction(nextAction);
        }
        setStep('confirm');
      })
      .catch((e) => { if (!cancelled && active.current) { setError(e.message); setStep('confirm'); } });
    return () => { cancelled = true; };
  }, [button]);

  const verb = action === 'deactivate' ? 'Отключить' : 'Подключить';

  const send = async () => {
    if (pending.current || !active.current || !item || step !== 'confirm') return;
    pending.current = true;
    setError('');
    setStep('sending');
    try {
      const r = await checkService(item.id, action);
      if (!active.current) return;
      if (!r.query_id) throw new Error('Стенд не вернул запрос подтверждения. Запросите код ещё раз.');
      setQuery(r);
      setCode('');
      setStep('code');
    } catch (e) {
      if (!active.current) return;
      const extra = e.body && e.body.required_rub ? ` Нужно ${e.body.required_rub} ₽, на балансе ${e.body.balance_rub} ₽.` : '';
      setError(e.message + extra);
      setStep('confirm');
    } finally {
      pending.current = false;
    }
  };

  const confirm = async () => {
    if (pending.current || !active.current || step !== 'code' || code.length !== 6 || !query) return;
    pending.current = true;
    setError('');
    setStep('confirming');
    try {
      const r = await confirmService(query.query_id, code.trim());
      active.current = false;
      onDone(r);
    } catch (e) {
      if (!active.current) return;
      setError(e.message);
      // Код истёк, попытки кончились, запрос не найден — нужен новый код.
      const needsNewCode = [10210, 10211, 10212].includes(Number(e.code));
      if (needsNewCode) { setQuery(null); setCode(''); }
      setStep(needsNewCode ? 'confirm' : 'code');
    } finally {
      pending.current = false;
    }
  };

  const price = item && (Number(item.price_rub) ? `${item.price_rub} ₽${item.period ? `, ${item.period}` : ''}` : 'бесплатно');
  const close = () => {
    // Уже отправленное подтверждение нельзя отменить закрытием формы.
    if (step === 'confirming') return;
    active.current = false;
    onClose();
  };

  return (
    <div className="sheet-backdrop" onClick={close}>
      <div className="sheet" onClick={(e) => e.stopPropagation()}>
        {step === 'loading' && <><div className="typing"><span /><span /><span /></div><button className="btn-ghost" onClick={close}>Отмена</button></>}

        {(step === 'confirm' || step === 'sending') && (
          <>
            <div className="sheet-tt">{item ? `${verb} «${item.name}»?` : 'Действие с услугой'}</div>
            {item && (
              <>
                <div className="sheet-kv"><span>Стоимость</span><b>{action === 'deactivate' ? 'бесплатно' : price}</b></div>
                <div className="sheet-note">{item.conditions}</div>
                <div className="sheet-note">Мы отправим SMS с кодом подтверждения на ваш номер.</div>
              </>
            )}
            {error && <div className="form-err">{error}</div>}
            <div className="sheet-btns">
              {item && (
                <button className="btn-fill" disabled={step === 'sending'} onClick={send}>
                  {step === 'sending' ? 'Отправляем код…' : verb}
                </button>
              )}
              <button className="btn-ghost" onClick={close}>Отмена</button>
            </div>
          </>
        )}

        {(step === 'code' || step === 'confirming') && (
          <>
            <div className="sheet-tt">Введите код из SMS</div>
            <div className="sheet-note">
              Код отправлен на ваш номер. На стенде SMS приходят в{' '}
              <a href={phoneUrl()} target="_blank" rel="noopener noreferrer">телефон абонента</a>.
            </div>
            <input className="code-input" value={code} autoFocus inputMode="numeric" maxLength={6}
              placeholder="••••••" onChange={(e) => setCode(e.target.value.replace(/\D/g, ''))}
              onKeyDown={(e) => e.key === 'Enter' && code.length === 6 && step === 'code' && confirm()} />
            {error && <div className="form-err">{error}</div>}
            <div className="sheet-btns">
              <button className="btn-fill" disabled={code.length !== 6 || step === 'confirming'} onClick={confirm}>
                {step === 'confirming' ? 'Проверяем…' : 'Подтвердить'}
              </button>
              <button className="btn-ghost" disabled={step === 'confirming'} onClick={close}>Отмена</button>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
