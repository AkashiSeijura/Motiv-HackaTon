import React from 'react';
import { nextChargeDate } from '../profile';

const amount = (value) => value == null ? '—' : `${Number(value).toLocaleString('ru-RU', { maximumFractionDigits: 2 })} ₽`;

export default function DetailsScreen({ screen, profile, error, onRetry, onChat }) {
  const tariff = screen === 'tariff';
  const plan = profile?.billing?.tariff?.tariffPlan || {};
  const packs = profile?.billing?.resourcePack || [];
  const services = profile?.billing?.services?.service || [];
  const operations = profile?.detalization?.operations || [];
  return (
    <div className="screen-body details-screen">
      <div className="topbar"><div className="topbar-title">{tariff ? 'Мой тариф' : 'Расходы'}</div></div>
      {error ? <div className="card"><div className="form-err">{error}</div><button className="btn-ghost" onClick={onRetry}>Повторить</button></div> : !profile ?
        <div className="card">Загружаем данные…</div> : tariff ? <>
          <div className="card detail-card"><span className="detail-eyebrow">Ваш тариф</span><h1>{plan.name || 'Нет данных'}</h1>
            <div className="detail-row"><span>Абонентская плата</span><strong>{amount(profile.roaming?.tariff?.constructor?.abon)}</strong></div>
            <div className="detail-row"><span>Следующее списание</span><strong>{nextChargeDate(profile) || '—'}</strong></div>
          </div>
          <div className="card detail-card"><h2>Остатки пакетов</h2>{packs.length ? packs.map((pack, i) => <div className="detail-row" key={i}><span>{pack.unit_name}</span><strong>{pack.volume} {pack.nominal != null ? `из ${pack.nominal}` : ''}</strong></div>) : <p>Данные об остатках недоступны</p>}</div>
          <div className="card detail-card"><h2>Подключённые услуги</h2>{services.length ? services.map((service, i) => <div className="detail-row" key={service.id || i}><span>{service.fullName || service.name || `Услуга ${service.id}`}</span><strong>{service.is_blocked ? 'Заблокирована' : 'Подключена'}</strong></div>) : <p>Данные об услугах недоступны</p>}</div>
        </> : <div className="card detail-card"><h1>Последние операции</h1>{operations.length ? operations.map((op, i) => <div className="detail-row" key={i}><span>{op.name || op.description || op.type || 'Операция'}{op.date && <small>{op.date}</small>}</span><strong>{amount(op.price)}</strong></div>) : <p>Детализация пока недоступна</p>}</div>}
      {profile && <div className="details-help"><button className="btn-ghost btn-block" onClick={() => onChat(tariff ? 'Расскажите о моём тарифе' : 'Почему списались деньги?', screen)}>Спросить ассистента</button></div>}
    </div>
  );
}
