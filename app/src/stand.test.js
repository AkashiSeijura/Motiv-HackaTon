import { login, logout, handoff, getPayment, confirmService, withToken, STAND_URL } from './stand';
const response = (body) => ({ status: 200, ok: true, json: async () => body });
beforeEach(async () => {
  global.fetch = jest.fn().mockResolvedValue(response({ access_token: 'fake-token', refresh_token: 'fake-refresh' }));
  await login('test-number', 'test-password'); global.fetch.mockClear();
});
afterEach(logout);
test('handoff отправляет четыре контрактных поля и Bearer текущего абонента', async () => {
  const payload = { question: 'Проблема APN', intent: 'internet_down', checked: ['Профиль'], summary: 'APN настроен' };
  global.fetch.mockResolvedValue(response({ ticket_id: 'ticket-1' })); await handoff(payload);
  expect(global.fetch).toHaveBeenCalledWith(`${STAND_URL}/handoff`, expect.objectContaining({ method: 'POST', headers: expect.objectContaining({ Authorization: 'Bearer fake-token' }), body: JSON.stringify(payload) }));
});
test.each([{}, { ticket_id: null }, { ticket_id: {} }])('handoff не принимает ответ без номера %j', async (body) => {
  global.fetch.mockResolvedValue(response(body)); await expect(handoff({ question: 'q', intent: null, checked: [], summary: '' })).rejects.toThrow('номер обращения');
});
test('статус платежа проверяется GET-запросом, а не вызовом pay', async () => {
  global.fetch.mockResolvedValue(response({ status: 'pending' })); await getPayment('id/1');
  expect(global.fetch).toHaveBeenCalledWith(`${STAND_URL}/payment/id%2F1`, expect.objectContaining({ method: 'GET', body: undefined }));
});
test.each([{}, { ok: false }])('услуга не считается изменённой без ok=true: %j', async (body) => {
  global.fetch.mockResolvedValue(response(body)); await expect(confirmService('request-1', '123456')).rejects.toThrow('не подтвердил');
});
test('токен добавляется только к оплате на стенде, внешняя капча открывается без него', () => {
  expect(withToken(`${STAND_URL}/pay/id-1`)).toContain('#token=fake-token');
  expect(withToken('https://captcha.motivtelecom.ru/')).toBe('https://captcha.motivtelecom.ru/');
});
