import React, { useState } from 'react';
import { logout, resetSubscriber, phoneUrl } from '../stand';

// Меню абонента: телефон с SMS, сброс данных на стенде, смена абонента.
export default function AccountMenu({ onClose, onChanged, onLogout }) {
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const reset = async () => {
    setBusy(true); setError('');
    try { await resetSubscriber(); await onChanged(); onClose(); }
    catch (e) { setError(e.message); }
    finally { setBusy(false); }
  };
  return (
    <div className="sheet-backdrop" onClick={onClose}>
      <div className="sheet" onClick={(e) => e.stopPropagation()}>
        <div className="sheet-tt">Абонент</div>
        <a className="sheet-row" href={phoneUrl()} target="_blank" rel="noopener noreferrer" onClick={onClose}>
          📱 Телефон абонента (входящие SMS)
        </a>
        {error && <div className="form-err" role="alert">{error}</div>}
        <button className="sheet-row" disabled={busy} onClick={reset}>↺ Вернуть данные абонента в исходное состояние</button>
        <button className="sheet-row" onClick={() => { logout(); onLogout(); }}>⇄ Сменить абонента</button>
        <button className="sheet-row muted" onClick={onClose}>Закрыть</button>
      </div>
    </div>
  );
}
