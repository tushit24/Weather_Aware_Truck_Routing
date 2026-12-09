import { afterEach, describe, expect, it } from 'vitest';
import {
  getBrowserTimezoneLabel,
  getDepartureBounds,
  localDatetimeToOffsetIso,
} from './datetime';

declare const process: { env: Record<string, string | undefined> };

describe('datetime timezone and departure helpers', () => {
  const originalTz = process.env.TZ;

  afterEach(() => {
    if (originalTz === undefined) {
      delete process.env.TZ;
    } else {
      process.env.TZ = originalTz;
    }
  });

  it('converts datetime-local to ISO-8601 with positive offset in Asia/Kolkata', () => {
    process.env.TZ = 'Asia/Kolkata';
    expect(localDatetimeToOffsetIso('2026-12-10T14:30')).toBe(
      '2026-12-10T14:30:00+05:30',
    );
    const label = getBrowserTimezoneLabel(new Date('2026-12-10T12:00:00Z'));
    expect(label).toContain('UTC+05:30');
  });

  it('converts datetime-local across standard and DST dates in America/Chicago', () => {
    process.env.TZ = 'America/Chicago';

    // Winter / standard time (CST = UTC-06:00)
    expect(localDatetimeToOffsetIso('2026-01-15T09:00')).toBe(
      '2026-01-15T09:00:00-06:00',
    );

    // DST boundary on 2026-03-08: 01:30 AM is CST (-06:00), 03:30 AM is CDT (-05:00)
    expect(localDatetimeToOffsetIso('2026-03-08T01:30')).toBe(
      '2026-03-08T01:30:00-06:00',
    );
    expect(localDatetimeToOffsetIso('2026-03-08T03:30')).toBe(
      '2026-03-08T03:30:00-05:00',
    );

    const winterLabel = getBrowserTimezoneLabel(
      new Date('2026-01-15T12:00:00Z'),
    );
    const summerLabel = getBrowserTimezoneLabel(
      new Date('2026-07-15T12:00:00Z'),
    );
    expect(winterLabel).toContain('UTC-06:00');
    expect(summerLabel).toContain('UTC-05:00');
  });

  it('computes min, default, and 15-day max departure bounds accurately', () => {
    process.env.TZ = 'UTC';
    const fixedNow = new Date('2026-12-10T10:25:00Z');
    const bounds = getDepartureBounds(fixedNow);

    expect(bounds.minDeparture).toBe('2026-12-10T10:25');
    expect(bounds.defaultDeparture).toBe('2026-12-10T11:00');
    expect(bounds.maxDeparture).toBe('2026-12-25T10:25');
  });
});
