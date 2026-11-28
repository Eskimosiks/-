import { test } from 'node:test';
import assert from 'node:assert/strict';
import { addDays, dateContext, fmtDue, nextOccurrence, nowLocal, shortDue, weekday } from '../src/time.ts';

const NOW = '2026-11-28 14:00'; // суббота

test('nowLocal учитывает часовой пояс', () => {
  assert.equal(nowLocal('Europe/Warsaw', new Date('2026-11-28T23:30:00Z')), '2026-11-29 00:30');
  assert.equal(nowLocal('Europe/Warsaw', new Date('2026-07-01T10:00:00Z')), '2026-07-01 12:00');
});
test('weekday', () => { assert.equal(weekday(NOW), 5); assert.equal(weekday('2026-11-30 09:00'), 0); });
test('fmtDue', () => {
  assert.equal(fmtDue('2026-11-28 18:00', 1, NOW), 'сегодня 18:00');
  assert.equal(fmtDue('2026-11-29 09:00', 0, NOW), 'завтра');
  assert.equal(fmtDue('2026-12-04 18:00', 1, NOW), 'пт 04.12 18:00');
  assert.equal(fmtDue('2026-12-25 09:00', 0, NOW), '25.12.2026');
  assert.equal(fmtDue(null, 0, NOW), 'без срока');
});
test('shortDue', () => {
  assert.equal(shortDue('2026-11-28 18:00', 1, NOW), '18:00');
  assert.equal(shortDue('2026-11-27 18:00', 1, NOW), '⚠️');
  assert.equal(shortDue('2026-12-01 09:00', 0, NOW), 'вт');
});
test('nextOccurrence', () => {
  assert.equal(nextOccurrence('2026-11-30 09:00', 'weekly'), '2026-12-07 09:00');
  assert.equal(nextOccurrence('2026-11-27 08:00', 'weekdays'), '2026-11-30 08:00');
  assert.equal(nextOccurrence('2027-01-31 10:00', 'monthly'), '2027-02-28 10:00');
  assert.equal(nextOccurrence('2026-12-15 10:00', 'monthly'), '2027-01-15 10:00');
  assert.equal(addDays('2026-12-31 10:00', 1), '2027-01-01 10:00');
});
test('dateContext', () => {
  assert.equal(dateContext(NOW), '[сейчас: суббота, 28.11.2026 14:00 | дальше: вс 29.11, пн 30.11, вт 01.12, ср 02.12, чт 03.12, пт 04.12, сб 05.12]');
});
