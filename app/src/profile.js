// Совпадает с порядком и форматом даты в правилах агента.
export function nextChargeDate(profile) {
  const candidates = [
    [profile?.roaming?.charge_date, /^(\d{4})-(\d{2})-(\d{2})$/, true],
    [profile?.billing?.tariff?.tariffPlan?.nextChargeDate, /^(\d{2})\.(\d{2})\.(\d{4})$/, false],
  ];
  for (const [value, pattern, iso] of candidates) {
    if (typeof value !== 'string') continue;
    const match = pattern.exec(value);
    if (!match) continue;
    const [year, month, day] = iso ? [match[1], match[2], match[3]] : [match[3], match[2], match[1]];
    const date = new Date(0);
    date.setUTCHours(0, 0, 0, 0);
    date.setUTCFullYear(Number(year), Number(month) - 1, Number(day));
    if (Number(year) > 0 && date.getUTCFullYear() === Number(year) && date.getUTCMonth() === Number(month) - 1 && date.getUTCDate() === Number(day)) {
      return `${day}.${month}.${year}`;
    }
  }
  return null;
}
