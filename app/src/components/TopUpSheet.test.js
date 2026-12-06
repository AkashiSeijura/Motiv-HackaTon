import React from 'react';
import TopUpSheet from './TopUpSheet';
import { getProfile, createPaymentLink, getPayment } from '../stand';
import { act, render, button, click, change, deferred } from '../testing/helpers';

jest.mock('../stand', () => ({ getProfile: jest.fn(), createPaymentLink: jest.fn(), getPayment: jest.fn(), withToken: (url) => url }));
let view; let onDone;
beforeEach(() => {
  jest.clearAllMocks(); onDone = jest.fn();
  getProfile.mockResolvedValue({ payment_limit: { limit_rub: 15000, left_rub: 12000 } });
  createPaymentLink.mockResolvedValue({ payment_id: 'payment-1', url: '/pay/payment-1', amount_rub: 193.01 });
  getPayment.mockResolvedValue({ payment_id: 'payment-1', status: 'pending' });
});
afterEach(async () => { if (view) await view.unmount(); view = null; });
async function open(amount) { view = await render(<TopUpSheet amount={amount} onDone={onDone} onClose={jest.fn()} />); }
async function create() { await open(193.01); await click(button(view.container, 'Продолжить')); }

test.each([undefined, 193.01])('открытие с суммой %s не создаёт платёж без согласия', async (amount) => {
  await open(amount);
  expect(view.container.querySelector('input').value).toBe(amount ? '193,01' : '');
  expect(button(view.container, 'Продолжить').disabled).toBe(!amount);
  expect(createPaymentLink).not.toHaveBeenCalled();
});
test.each(['0', '0,99', '1,001', '1,2,3'])('некорректная сумма %s не отправляется', async (value) => {
  await open(); await change(view.container.querySelector('input'), value);
  expect(button(view.container, 'Продолжить').disabled).toBe(true); expect(createPaymentLink).not.toHaveBeenCalled();
});
test('создаёт ссылку с введённой суммой; открытие страницы не подтверждает платёж', async () => {
  await create(); expect(createPaymentLink).toHaveBeenCalledWith(193.01);
  const link = view.container.querySelector('a'); expect(link.getAttribute('href')).toBe('/pay/payment-1');
  expect(link.target).toBe('_blank'); expect(onDone).not.toHaveBeenCalled(); expect(getPayment).not.toHaveBeenCalled();
});
test('pending оставляет форму открытой и даёт повторить проверку; paid завершает', async () => {
  await create(); await click(button(view.container, 'Проверить оплату'));
  expect(getPayment).toHaveBeenCalledWith('payment-1'); expect(onDone).not.toHaveBeenCalled();
  expect(view.container.textContent).toContain('пока не подтверждён');
  getPayment.mockResolvedValue({ payment_id: 'payment-1', status: 'paid' });
  await click(button(view.container, 'Проверить оплату')); expect(onDone).toHaveBeenCalledTimes(1);
});
test('ошибка сети и неизвестный статус не создают ложную квитанцию', async () => {
  await create(); getPayment.mockRejectedValueOnce(new Error('Нет связи'));
  await click(button(view.container, 'Проверить оплату')); expect(view.container.textContent).toContain('Нет связи');
  getPayment.mockResolvedValueOnce({}); await click(button(view.container, 'Проверить оплату'));
  expect(view.container.textContent).toContain('Не удалось определить статус'); expect(onDone).not.toHaveBeenCalled();
});
test('истёкшая ссылка позволяет создать новую с прежней суммой', async () => {
  await create(); getPayment.mockResolvedValue({ status: 'expired' }); await click(button(view.container, 'Проверить оплату'));
  expect(view.container.textContent).toContain('Срок ссылки истёк'); expect(view.container.querySelector('input').value).toBe('193,01');
  expect(onDone).not.toHaveBeenCalled(); await click(button(view.container, 'Продолжить')); expect(createPaymentLink).toHaveBeenCalledTimes(2);
});
test('возврат со страницы оплаты проверяет фактический статус', async () => {
  await create(); getPayment.mockResolvedValue({ status: 'paid' });
  await act(async () => window.dispatchEvent(new Event('focus')));
  expect(onDone).toHaveBeenCalledWith({ status: 'paid' });
});
test('двойной клик создаёт только одну ссылку', async () => {
  await open(193.01); const pending = deferred(); createPaymentLink.mockReturnValue(pending.promise);
  await act(async () => { const b = button(view.container, 'Продолжить'); b.click(); b.click(); });
  expect(createPaymentLink).toHaveBeenCalledTimes(1);
  await act(async () => pending.resolve({ payment_id: 'payment-1', url: '/pay/payment-1', amount_rub: 193.01 }));
});
