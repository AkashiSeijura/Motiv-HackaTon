import React from 'react';

// Экран «Поддержка» — точная копия оригинала (motiv_screens_2.html, экран 2).
export default function SupportScreen({ onOpenChat }) {
  return (
    <div className="screen-body">
      <div className="topbar"><div className="topbar-title">Поддержка</div></div>

      <div className="card qna">
        <div className="qna-text">
          <div className="qna-tt">Вопросы и Ответы</div>
          <div className="qna-sub">Главное, что интересует абонентов</div>
        </div>
        <img className="qna-sticker" src={`${process.env.PUBLIC_URL}/qna-sticker.png`} alt="" />
      </div>

      <button type="button" className="row support-link support-button" onClick={onOpenChat}>
        <div className="row-ic">
          <svg viewBox="0 0 24 24" fill="none" stroke="#f37021" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">
            <path d="M4.5 6h15v9.5h-9.5l-3 2.8v-2.8h-2.5z" />
          </svg>
        </div>
        <div>
          <div className="row-tt">Чат с ассистентом</div>
          <div className="row-sub">Ответы на вопросы по сервисам и услугам Мотив</div>
        </div>
      </button>

      <a className="row support-link" href="https://motivtelecom.ru/sverdlovsk_oblast/support" target="_blank" rel="noopener noreferrer">
        <div className="row-ic">?</div><div><div className="row-tt">Вопросы и ответы</div><div className="row-sub">Раздел поддержки на сайте МОТИВ</div></div>
      </a>
      <a className="row support-link" href="tel:88002400000">
        <div className="row-ic">☎</div><div><div className="row-tt">Позвонить в поддержку</div><div className="row-sub">8 800 240-00-00</div></div>
      </a>

      <div className="version">Тестовый стенд ENIGMA HACK</div>
    </div>
  );
}
