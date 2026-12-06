import React, { useState, useEffect, useRef, useCallback } from 'react';
import { runAgent } from '../agent';
import { getToken, handoff, withToken } from '../stand';
import { IconBack, IconBot, IconSend, IconCopy, IconCheck } from '../icons';
import Hourglass from '../components/Hourglass';
import ServiceSheet from '../components/ServiceSheet';
import TopUpSheet from '../components/TopUpSheet';

const SUGGESTED = ['Не работает интернет', 'Почему списались деньги?', 'Сколько у меня осталось ГБ?'];
const now = () => new Date().toLocaleTimeString('ru', { hour: '2-digit', minute: '2-digit' });
let seq = 0;
const nid = () => `${Date.now()}-${seq++}`;

// **жирный** и [текст](https://…) без HTML-инъекций
function renderInline(text, keyBase) {
  const nodes = [];
  const re = /\*\*(.+?)\*\*|`([^`]+)`|\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g;
  let last = 0; let m; let i = 0;
  while ((m = re.exec(text)) !== null) {
    if (m.index > last) nodes.push(text.slice(last, m.index));
    if (m[1] !== undefined) nodes.push(<strong key={`${keyBase}-${i}`}>{m[1]}</strong>);
    else if (m[2] !== undefined) nodes.push(<code key={`${keyBase}-${i}`}>{m[2]}</code>);
    else nodes.push(<a key={`${keyBase}-${i}`} href={withToken(m[4])} target="_blank" rel="noopener noreferrer">{m[3]}</a>);
    last = re.lastIndex; i++;
  }
  if (last < text.length) nodes.push(text.slice(last));
  return nodes;
}
const formatText = (t) => String(t || '').split('\n').map((line, i) => <p key={i}>{renderInline(line, i)}</p>);

// Текст сообщения для истории, которую получает агент.
const asHistoryText = (m) => m.text
  || (m.card ? [m.card.title, ...(m.card.rows || []).map((r) => `${r.label}: ${r.value}`)].filter(Boolean).join('\n') : '');

export default function ChatScreen({ seed, onConsumeSeed, onBack, onProfileChanged }) {
  const [messages, setMessages] = useState([]);
  const [input, setInput] = useState('');
  const [busy, setBusy] = useState(false);
  const [waiting, setWaiting] = useState(false);    // ждём первое событие от агента
  const [persona, setPersona] = useState('assistant');
  const [handoffBusy, setHandoffBusy] = useState(false);
  const [topUp, setTopUp] = useState(null);         // кнопка пополнения { kind: 'topup', amount }
  const [sheet, setSheet] = useState(null);         // кнопка услуги, для которой открыт диалог подтверждения
  const [copiedId, setCopiedId] = useState(null);
  const messagesRef = useRef(messages);
  const handoffPending = useRef(false);
  messagesRef.current = messages;
  const endRef = useRef(null);
  const seeded = useRef(false);

  useEffect(() => { endRef.current?.scrollIntoView({ behavior: 'smooth' }); }, [messages, waiting]);

  const push = useCallback((m) => setMessages((prev) => [...prev, { id: nid(), time: now(), ...m }]), []);
  const patch = useCallback((id, fn) => setMessages((prev) => prev.map((m) => (m.id === id ? fn(m) : m))), []);

  const doHandoff = useCallback(async (ev) => {
    if (handoffPending.current) return;
    handoffPending.current = true;
    setHandoffBusy(true);
    const question = ev.question || [...messagesRef.current].reverse().find((m) => m.role === 'user')?.text || '';
    const payload = { summary: ev.summary ?? '', question, checked: ev.checked ?? [], intent: ev.intent ?? null };
    try {
      const r = await handoff(payload);
      setPersona('operator');
      push({ role: 'assistant', system: true, text: `Обращение передано оператору. Номер обращения: **${r.ticket_id}**.` });
    } catch (e) {
      handoffPending.current = false;
      push({ role: 'assistant', error: true, text: `Не удалось передать оператору: ${e.message}`,
        buttons: [{ ...payload, kind: 'handoff', label: 'Повторить передачу' }] });
    } finally {
      setHandoffBusy(false);
    }
  }, [push]);

  const send = useCallback(async (raw) => {
    const text = (raw !== undefined ? raw : input).trim();
    if (!text || busy || handoffPending.current || persona === 'operator') return;
    setInput('');
    const history = messagesRef.current
      .filter((m) => !m.steps && !m.system && (m.role === 'user' || m.role === 'assistant'))
      .map((m) => ({ role: m.role, content: asHistoryText(m) }))
      .filter((m) => m.content);
    push({ role: 'user', text });

    setBusy(true);
    setWaiting(true);
    let stepsId = null;
    const closeSteps = () => { if (stepsId) patch(stepsId, (m) => ({ ...m, done: true })); };
    try {
      for await (const ev of runAgent({ message: text, history, token: getToken() })) {
        setWaiting(false);
        if (!ev || !ev.type) continue;
        if (ev.type === 'status') {
          if (!stepsId) {
            stepsId = nid();
            setMessages((prev) => [...prev, { id: stepsId, role: 'assistant', steps: [ev.label], time: now() }]);
          } else {
            patch(stepsId, (m) => ({ ...m, steps: [...m.steps, ev.label] }));
          }
        } else if (ev.type === 'message') {
          closeSteps();
          push({ role: 'assistant', text: ev.text, buttons: ev.buttons?.map((b) => b.kind === 'handoff' ? { ...b, question: b.question || text } : b) });
        } else if (ev.type === 'card') {
          closeSteps();
          push({ role: 'assistant', card: { title: ev.title, rows: ev.rows || [] }, buttons: ev.buttons?.map((b) => b.kind === 'handoff' ? { ...b, question: b.question || text } : b) });
        } else if (ev.type === 'handoff') {
          closeSteps();
          await doHandoff({ ...ev, question: ev.question || text });
        } else if (ev.type === 'error') {
          closeSteps();
          push({ role: 'assistant', error: true, text: ev.text });
        }
      }
    } catch (e) {
      push({ role: 'assistant', error: true, text: `Агент недоступен: ${e.message}` });
    } finally {
      closeSteps();
      setWaiting(false);
      setBusy(false);
    }
  }, [input, busy, persona, doHandoff, push, patch]);

  useEffect(() => {
    if (seed && !seeded.current) {
      seeded.current = true;
      send(seed);
      onConsumeSeed?.();
    }
  }, [seed, send, onConsumeSeed]);

  const onButton = (b) => {
    if (handoffPending.current && b.kind !== 'link') return;
    if (b.kind === 'reply') send(b.text || b.label);
    else if (b.kind === 'link' && b.url) window.open(withToken(b.url), '_blank', 'noopener');
    else if (b.kind === 'topup') setTopUp(b);
    else if (b.kind === 'service') setSheet(b);
    else if (b.kind === 'handoff') doHandoff(b);
  };

  const onServiceDone = (r) => {
    setSheet(null);
    push({ role: 'assistant', text: `✅ ${r.message}` });
    onProfileChanged?.();
  };

  const copy = (m) => {
    navigator.clipboard?.writeText(asHistoryText(m)).catch(() => {});
    setCopiedId(m.id);
    setTimeout(() => setCopiedId(null), 1500);
  };

  const clear = () => { setMessages([]); setPersona('assistant'); setInput(''); handoffPending.current = false; };

  return (
    <>
      <div className="conv">
        <button className="conv-back" onClick={onBack} aria-label="Назад"><IconBack /></button>
        <div className="conv-av">
          <img src={`${process.env.PUBLIC_URL}/${persona === 'operator' ? 'operator.jpg' : 'assistent.jpg'}`} alt="" />
        </div>
        <div className="conv-meta">
          <div className="conv-name">{persona === 'operator' ? 'Оператор поддержки' : 'Виртуальный ассистент'}</div>
          <div className="conv-status online">● {handoffBusy ? 'Передаём обращение…' : persona === 'operator' ? 'Обращение передано оператору' : 'Онлайн'}</div>
        </div>
        {messages.length > 0 && <button className="conv-clear" disabled={busy || handoffBusy} onClick={clear}>Очистить</button>}
      </div>

      <div className="screen-body chat-body">
        {messages.length === 0 && !waiting && (
          <div className="chat-empty">
            <div className="chat-empty-ic"><IconBot /></div>
            <div>
              <div className="chat-empty-tt">Чем помочь?</div>
              <div className="chat-empty-sub">Опишите проблему со связью, интернетом или списанием — разберёмся вместе</div>
            </div>
            <div className="chips">
              {SUGGESTED.map((s) => <button key={s} className="chip" onClick={() => send(s)}>{s}</button>)}
            </div>
          </div>
        )}

        {messages.map((m) => {
          if (m.steps) {
            return (
              <div key={m.id} className="diag-steps">
                {m.steps.map((label, i) => {
                  const active = !m.done && i === m.steps.length - 1;
                  return (
                    <div key={i} className={'diag-step' + (active ? '' : ' done')}>
                      {active ? <Hourglass /> : <span className="tick">✓</span>}<span>{label}</span>
                    </div>
                  );
                })}
              </div>
            );
          }
          const isUser = m.role === 'user';
          return (
            <React.Fragment key={m.id}>
              <div className={'msg ' + (isUser ? 'out' : 'in') + (m.error ? ' err' : '') + (m.system ? ' sys' : '')}>
                {m.card ? (
                  <div className="kv-card">
                    {m.card.title && <div className="kv-title">{m.card.title}</div>}
                    {m.card.rows.map((r, i) => (
                      <div key={i} className="kv-row"><span>{r.label}</span><b>{r.value}</b></div>
                    ))}
                  </div>
                ) : formatText(m.text)}
                {m.buttons && m.buttons.length > 0 && (
                  <div className="msg-actions-row">
                    {m.buttons.map((b, i) => (
                      <button key={i} className={'msg-action-btn' + (i > 0 ? ' secondary' : '')}
                        disabled={(busy || handoffBusy || persona === 'operator') && b.kind !== 'link'} onClick={() => onButton(b)}>
                        {b.label}
                      </button>
                    ))}
                  </div>
                )}
                <span className="t">{m.time}</span>
              </div>
              {!isUser && !m.system && (
                <div className="msg-actions">
                  <button className={'msg-action' + (copiedId === m.id ? ' done' : '')} onClick={() => copy(m)}>
                    {copiedId === m.id ? <IconCheck /> : <IconCopy />}
                    {copiedId === m.id ? 'Скопировано' : 'Копировать'}
                  </button>
                </div>
              )}
            </React.Fragment>
          );
        })}

        {waiting && <div className="typing"><span /><span /><span /></div>}
        <div ref={endRef} />
      </div>

      {persona === 'operator' && <div className="handoff-hint" role="status">Нажмите «Очистить», чтобы вернуться к ассистенту.</div>}
      <div className="inputbar">
        <input type="text" value={input} disabled={handoffBusy || persona === 'operator'} onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => e.key === 'Enter' && send()} placeholder={persona === 'operator' ? 'Чат передан оператору' : 'Задайте свой вопрос'} />
        <button className="send-btn" disabled={!input.trim() || busy || handoffBusy || persona === 'operator'} onClick={() => send()} aria-label="Отправить">
          <IconSend />
        </button>
      </div>

      {topUp && <TopUpSheet amount={topUp.amount} onClose={() => setTopUp(null)}
        onDone={() => { setTopUp(null); push({ role: 'assistant', system: true, text: 'Платёж подтверждён. Обновляем баланс.' }); onProfileChanged?.(); }} />}
      {sheet && <ServiceSheet button={sheet} onDone={onServiceDone} onClose={() => setSheet(null)} />}
    </>
  );
}
