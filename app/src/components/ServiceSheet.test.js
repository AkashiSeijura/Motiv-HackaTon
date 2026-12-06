import React from 'react';
import ServiceSheet from './ServiceSheet';
import { getProfile, checkService, confirmService } from '../stand';
import { act, render, button, click, change, deferred } from '../testing/helpers';

jest.mock('../stand', () => ({ getProfile: jest.fn(), checkService: jest.fn(), confirmService: jest.fn(), phoneUrl: () => '/phone' }));
const service = { id: 1740, name: 'Пакет 3 ГБ', price_rub: 230, period: 'разово', conditions: 'Пакет действует 30 дней', can_activate: true, can_deactivate: true };
let view;
let onDone;
let onClose;
beforeEach(() => {
  jest.clearAllMocks();
  getProfile.mockResolvedValue({ available_services: [service] });
  checkService.mockResolvedValue({ query_id: 'request-1' });
  confirmService.mockResolvedValue({ ok: true, message: 'Услуга изменена' });
  onDone = jest.fn(); onClose = jest.fn();
});
afterEach(async () => { if (view) await view.unmount(); view = null; });
async function open(action = 'activate') {
  view = await render(<ServiceSheet button={{ service_id: 1740, action }} onDone={onDone} onClose={onClose} />);
}
async function enterCode() {
  await click(button(view.container, 'Подключить'));
  await change(view.container.querySelector('input'), '123456');
}

test.each(['activate', 'deactivate'])('%s: цена и условия до согласия; закрытие не отправляет SMS', async (action) => {
  await open(action);
  expect(view.container.textContent).toContain(service.conditions);
  expect(view.container.textContent).toContain(action === 'activate' ? '230 ₽, разово' : 'бесплатно');
  expect(checkService).not.toHaveBeenCalled();
  await click(button(view.container, 'Отмена'));
  expect(onClose).toHaveBeenCalledTimes(1);
  expect(checkService).not.toHaveBeenCalled();
  expect(confirmService).not.toHaveBeenCalled();
});
test.each(['activate', 'deactivate'])('%s: SMS только после согласия, изменение только после ввода кода', async (action) => {
  await open(action);
  await click(button(view.container, action === 'activate' ? 'Подключить' : 'Отключить'));
  expect(checkService).toHaveBeenCalledWith(1740, action);
  expect(confirmService).not.toHaveBeenCalled();
  expect(button(view.container, 'Подтвердить').disabled).toBe(true);
  await change(view.container.querySelector('input'), '123456');
  await click(button(view.container, 'Подтвердить'));
  expect(confirmService).toHaveBeenCalledWith('request-1', '123456');
  expect(onDone).toHaveBeenCalledTimes(1);
});
test('отмена после SMS не подтверждает услугу', async () => {
  await open(); await enterCode(); await click(button(view.container, 'Отмена'));
  expect(confirmService).not.toHaveBeenCalled(); expect(onDone).not.toHaveBeenCalled();
});
test('неверный код виден, верный можно ввести в тот же запрос', async () => {
  confirmService.mockRejectedValueOnce(Object.assign(new Error('Неверный код'), { code: 10213 }));
  await open(); await enterCode(); await click(button(view.container, 'Подтвердить'));
  expect(view.container.textContent).toContain('Неверный код'); expect(onDone).not.toHaveBeenCalled();
  await change(view.container.querySelector('input'), '654321'); await click(button(view.container, 'Подтвердить'));
  expect(confirmService).toHaveBeenLastCalledWith('request-1', '654321'); expect(onDone).toHaveBeenCalledTimes(1);
});
test.each([10210, '10211', 10212])('код %s: требуется новое согласие и новый запрос', async (code) => {
  confirmService.mockRejectedValueOnce(Object.assign(new Error('Запрос больше не действует'), { code }));
  await open(); await enterCode(); await click(button(view.container, 'Подтвердить'));
  expect(view.container.querySelector('input')).toBeNull();
  expect(checkService).toHaveBeenCalledTimes(1); expect(onDone).not.toHaveBeenCalled();
  checkService.mockResolvedValueOnce({ query_id: 'request-2' });
  await click(button(view.container, 'Подключить')); await change(view.container.querySelector('input'), '654321');
  await click(button(view.container, 'Подтвердить'));
  expect(confirmService).toHaveBeenLastCalledWith('request-2', '654321');
});
test('при недоступном действии SMS отправить нельзя', async () => {
  getProfile.mockResolvedValue({ available_services: [{ ...service, can_activate: false }] });
  await open(); expect(view.container.textContent).toContain('сейчас недоступно');
  expect(checkService).not.toHaveBeenCalled(); expect(view.container.querySelector('.btn-fill')).toBeNull();
});
test('отмена доступна во время загрузки и игнорирует запоздавший ответ', async () => {
  const pending = deferred(); getProfile.mockReturnValue(pending.promise);
  await open(); await click(button(view.container, 'Отмена'));
  await act(async () => pending.resolve({ available_services: [service] }));
  expect(view.container.querySelector('.btn-fill')).toBeNull(); expect(checkService).not.toHaveBeenCalled();
});
test('двойной клик отправляет одно SMS; во время confirm закрытие заблокировано', async () => {
  await open();
  const pending = deferred(); checkService.mockReturnValue(pending.promise);
  await act(async () => { const send = button(view.container, 'Подключить'); send.click(); send.click(); });
  expect(checkService).toHaveBeenCalledTimes(1);
  await act(async () => pending.resolve({ query_id: 'request-1' }));
  await change(view.container.querySelector('input'), '123456');
  const confirm = deferred(); confirmService.mockReturnValue(confirm.promise);
  await click(button(view.container, 'Подтвердить'));
  await click(view.container.querySelector('.sheet-backdrop'));
  expect(button(view.container, 'Отмена').disabled).toBe(true); expect(onClose).not.toHaveBeenCalled();
  await act(async () => confirm.resolve({ ok: true, message: 'Готово' })); expect(onDone).toHaveBeenCalledTimes(1);
});
