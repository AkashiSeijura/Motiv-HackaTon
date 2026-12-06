import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import { runAgent } from '../agent';
import { login } from '../stand';
import ChatScreen from './ChatScreen';

jest.mock('../agent', () => ({ runAgent: jest.fn() }));

const details = {
  question: 'Не работает интернет',
  intent: 'internet_down',
  checked: ['остаток пакета интернета', 'профиль абонента'],
  summary: 'В пакете 5 ГБ. Абоненту предложено проверить APN.',
};
const response = (status, body) => ({ status, ok: status < 400, json: async () => body });

let container;
let root;
const previousFetch = global.fetch;
const previousScroll = Element.prototype.scrollIntoView;

beforeEach(async () => {
  global.IS_REACT_ACT_ENVIRONMENT = true;
  Element.prototype.scrollIntoView = jest.fn();
  global.fetch = jest.fn().mockResolvedValueOnce(response(200, { access_token: 'test-token' }));
  await login('test-subscriber', 'test-password');
  global.fetch.mockClear();
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
  global.fetch = previousFetch;
  Element.prototype.scrollIntoView = previousScroll;
  delete global.IS_REACT_ACT_ENVIRONMENT;
});

const renderChat = (event) => {
  runAgent.mockImplementationOnce(async function* () { yield event; });
  return act(async () => root.render(<ChatScreen seed="Проверить интернет" />));
};

const click = (label) => {
  const button = [...container.querySelectorAll('button')].find((item) => item.textContent === label);
  expect(button).toBeDefined();
  return act(async () => button.click());
};

const posts = () => global.fetch.mock.calls.map(([url, options]) => {
  expect(new URL(url, 'http://test.invalid').pathname).toBe('/handoff');
  expect(options.method).toBe('POST');
  return JSON.parse(options.body);
});

test('retries the same automatic handoff after a successful HTTP response without a ticket', async () => {
  global.fetch.mockResolvedValueOnce(response(200, {}))
    .mockResolvedValueOnce(response(200, { ticket_id: 'TEST-SSE' }));

  await renderChat({ type: 'handoff', ...details });
  expect(container.textContent).toContain('Стенд не вернул номер обращения');
  expect(container.querySelector('.conv-name').textContent).toBe('Виртуальный ассистент');

  await click('Повторить передачу');
  expect(posts()).toEqual([details, details]);
  expect(container.querySelector('.conv-name').textContent).toBe('Оператор поддержки');
  expect(container.textContent).toContain('TEST-SSE');
});

test('sends the button diagnosis and allows another click after an HTTP error', async () => {
  global.fetch.mockResolvedValueOnce(response(503, { message: 'Тестовый сбой' }))
    .mockResolvedValueOnce(response(200, { ticket_id: 'TEST-BUTTON' }));

  await renderChat({ type: 'message', text: 'Проверьте APN',
    buttons: [{ kind: 'handoff', label: 'Позвать оператора', ...details }] });
  expect(posts()).toEqual([]);

  await click('Позвать оператора');
  expect(container.textContent).toContain('Тестовый сбой');
  expect(container.querySelector('.conv-name').textContent).toBe('Виртуальный ассистент');

  await click('Позвать оператора');
  expect(posts()).toEqual([details, details]);
  expect(container.textContent).toContain('TEST-BUTTON');
});
