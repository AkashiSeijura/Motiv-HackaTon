import React from 'react';
import ChatScreen from './ChatScreen';
import { runAgent } from '../agent';
import { login, logout } from '../stand';
import { act, render, button, click, change, deferred } from '../testing/helpers';

jest.mock('../agent', () => ({ runAgent: jest.fn() }));
const details = { question: 'Настроил APN, интернета всё равно нет', intent: 'internet_down', checked: ['Профиль проверен', 'Услуга интернета активна'], summary: 'Абонент настроил APN, проблема сохраняется.' };
const response = (body, status = 200) => ({ ok: status < 400, status, json: async () => body });
let view; let handoffResult; let paymentStatus; let onProfileChanged;
const requests = (suffix) => global.fetch.mock.calls.filter(([url]) => url.endsWith(suffix));
beforeEach(async () => {
  jest.clearAllMocks(); handoffResult = { ticket_id: 'ticket-42' }; paymentStatus = 'pending'; onProfileChanged = jest.fn();
  Element.prototype.scrollIntoView = jest.fn();
  global.fetch = jest.fn(async (url) => {
    if (url === '/oauth/token') return response({ access_token: 'test-token', refresh_token: 'test-refresh' });
    if (url.endsWith('/handoff')) return response(handoffResult);
    if (url.endsWith('/profile')) return response({ available_services: [{ id: 1244, name: 'Мобильный интернет', price_rub: 0, can_activate: true, conditions: 'Условия' }] });
    if (url.endsWith('/services/check')) return response({ query_id: 'sms-request' });
    if (url.endsWith('/services/confirm')) return response({ ok: true, message: 'Услуга подключена' });
    if (url.endsWith('/payment/link')) return response({ payment_id: 'payment-1', amount_rub: 193.01, url: '/pay/payment-1' });
    if (url.endsWith('/payment/payment-1')) return response({ payment_id: 'payment-1', status: paymentStatus });
    throw new Error('Unexpected request');
  });
  await login('test-subscriber', 'test-password'); global.fetch.mockClear();
});
afterEach(async () => { if (view) await view.unmount(); view = null; logout(); });
async function open(events) {
  runAgent.mockImplementation(async function* () { for (const event of events) yield event; });
  view = await render(<ChatScreen onProfileChanged={onProfileChanged} />);
}
async function send(text) { await change(view.container.querySelector('.inputbar input'), text); await click(view.container.querySelector('.send-btn')); }
function outgoing() { return JSON.parse(requests('/handoff')[0][1].body); }

test('автоматический handoff передаёт все четыре поля JSON и подтверждает ticket_id', async () => {
  await open([{ type: 'handoff', ...details }, { type: 'handoff', ...details }]); await send(details.question);
  expect(requests('/handoff')).toHaveLength(1); expect(outgoing()).toEqual(details);
  expect(view.container.textContent).toContain('ticket-42'); expect(view.container.querySelector('.inputbar input').disabled).toBe(true);
});
test.each(['message', 'card'])('handoff по кнопке в %s передаёт исходный контекст, даже после нового вопроса', async (type) => {
  const { question, ...withoutQuestion } = details;
  await open([{ type, text: 'Инструкция APN', title: 'APN', buttons: [{ kind: 'handoff', label: 'Позвать оператора', ...withoutQuestion }] }]);
  await send(question);
  runAgent.mockImplementation(async function* () { yield { type: 'message', text: 'Ответ на другой вопрос' }; });
  await send('Другой вопрос'); await click(button(view.container, 'Позвать оператора'));
  expect(requests('/handoff')).toHaveLength(1); expect(outgoing()).toEqual(details);
});
test('автоматическое событие без question использует текущий вопрос, в том числе при немедленном SSE', async () => {
  const { question, ...event } = details;
  await open([{ type: 'handoff', ...event }]); await send(question); expect(outgoing()).toEqual(details);
});
test.each([{}, { ticket_id: '' }, { ticket_id: '  ' }])('ответ без номера %j не подтверждает передачу и позволяет повторить тот же JSON', async (result) => {
  handoffResult = result; await open([{ type: 'handoff', ...details }]); await send(details.question);
  expect(view.container.textContent).not.toContain('Обращение передано оператору. Номер');
  expect(view.container.querySelector('.inputbar input').disabled).toBe(false);
  handoffResult = { ticket_id: 'retry-42' }; await click(button(view.container, 'Повторить передачу'));
  expect(requests('/handoff')).toHaveLength(2);
  expect(JSON.parse(requests('/handoff')[1][1].body)).toEqual(details); expect(view.container.textContent).toContain('retry-42');
});
test('ошибка HTTP позволяет повторить автоматическую передачу', async () => {
  const implementation = global.fetch.getMockImplementation();
  global.fetch.mockImplementationOnce(async () => response({ message: 'Стенд недоступен' }, 503));
  await open([{ type: 'handoff', ...details }]); await send(details.question);
  expect(view.container.textContent).toContain('Стенд недоступен'); expect(view.container.querySelector('.inputbar input').disabled).toBe(false);
  global.fetch.mockImplementation(implementation); await click(button(view.container, 'Повторить передачу'));
  expect(view.container.textContent).toContain('ticket-42');
});
test('до ответа стенда подтверждения нет; двойное нажатие не создаёт второе обращение', async () => {
  await open([{ type: 'message', text: 'APN', buttons: [{ kind: 'handoff', label: 'Позвать оператора', ...details }] }]); await send(details.question);
  const pending = deferred(); global.fetch.mockReturnValueOnce(pending.promise);
  await act(async () => { const b = button(view.container, 'Позвать оператора'); b.click(); b.click(); });
  expect(requests('/handoff')).toHaveLength(1); expect(view.container.textContent).not.toContain('ticket-42');
  expect(button(view.container, 'Очистить').disabled).toBe(true);
  await act(async () => pending.resolve(response({ ticket_id: 'ticket-42' })));
  expect(view.container.textContent).toContain('ticket-42');
});
test.each(['Погода на Марсе?', 'Непонятно', 'Какой баланс чужого номера?'])('ответ без handoff не создаёт обращения: %s', async (question) => {
  await open([{ type: 'message', text: 'Ответ или уточнение' }]); await send(question); expect(requests('/handoff')).toHaveLength(0);
});
test('успешная услуга обновляет профиль; открытие и отмена формы этого не делают', async () => {
  await open([{ type: 'message', text: 'Действие', buttons: [{ kind: 'service', label: 'Включить интернет', action: 'activate', service_id: 1244 }] }]);
  await send('Не работает интернет'); await click(button(view.container, 'Включить интернет'));
  expect(requests('/services/check')).toHaveLength(0); expect(onProfileChanged).not.toHaveBeenCalled();
  await click(button(view.container, 'Подключить')); await change(view.container.querySelector('.code-input'), '123456');
  await click(button(view.container, 'Подтвердить'));
  expect(onProfileChanged).toHaveBeenCalledTimes(1); expect(view.container.textContent).toContain('Услуга подключена');
});
test('баланс обновляется и квитанция появляется только после paid', async () => {
  await open([{ type: 'message', text: 'Пополнение', buttons: [{ kind: 'topup', label: 'Пополнить баланс' }] }]); await send('Где пополнить?');
  await click(button(view.container, 'Пополнить баланс'));
  expect(view.container.querySelector('.code-input').value).toBe('');
  await change(view.container.querySelector('.code-input'), '193,01'); await click(button(view.container, 'Продолжить'));
  expect(JSON.parse(requests('/payment/link')[0][1].body)).toEqual({ amount: 193.01 });
  await click(button(view.container, 'Проверить оплату')); expect(onProfileChanged).not.toHaveBeenCalled();
  paymentStatus = 'paid'; await click(button(view.container, 'Проверить оплату'));
  expect(onProfileChanged).toHaveBeenCalledTimes(1); expect(view.container.textContent).toContain('Платёж подтверждён');
});
