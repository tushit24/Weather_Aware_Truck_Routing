import { describe, expect, it } from 'vitest';
import type { RiskLevel } from '../api/client';
import {
  buildBaseHeatmapCollection,
  buildHeatmapFrameData,
  formatHeatmapHourLabel,
  getHeatmapHorizonState,
} from './heatmap';

describe('heatmap helpers', () => {
  it('builds base FeatureCollection with [lng, lat] and stable ids', () => {
    const base = buildBaseHeatmapCollection([
      [41.88, -87.63],
      [39.74, -104.99],
    ]);

    expect(base.features).toHaveLength(2);
    expect(base.features[0].id).toBe(0);
    expect(base.features[0].geometry.coordinates).toEqual([-87.63, 41.88]);
    expect(base.features[1].id).toBe(1);
    expect(base.features[1].geometry.coordinates).toEqual([-104.99, 39.74]);
  });

  it('reuses geometry references when swapping frame risk properties', () => {
    const base = buildBaseHeatmapCollection([
      [41.88, -87.63],
      [39.74, -104.99],
      [40.0, -95.0],
    ]);

    const frame = buildHeatmapFrameData(base, [0, 3, null]);

    expect(frame.features[0].geometry).toBe(base.features[0].geometry);
    expect(frame.features[1].geometry).toBe(base.features[1].geometry);
    expect(frame.features[0].properties.risk).toBe(0);
    expect(frame.features[1].properties.risk).toBe(3);
    expect(frame.features[2].properties.risk).toBe(-1);
  });

  it('formats hour offset into Hour N of 48 and date/time label with timezone', () => {
    const plus6 = formatHeatmapHourLabel('2026-12-10T12:00:00Z', 6, 48, 'UTC');
    expect(plus6.dateTimeText).toContain('Dec 10');
    expect(plus6.dateTimeText).toContain('UTC');
    expect(plus6.relativeText).toBe('Hour 6 of 48');
    expect(plus6.ariaValueText).toBe(`Hour 6 of 48, ${plus6.dateTimeText}`);

    const plus12 = formatHeatmapHourLabel(
      '2026-12-10T12:00:00Z',
      12,
      48,
      'UTC',
    );
    expect(plus12.dateTimeText).toContain('Dec 11');
    expect(plus12.relativeText).toBe('Hour 12 of 48');
  });

  it('limits slider hours and labels beyond-horizon frames near the 15-day limit', () => {
    const frames: (RiskLevel | null)[][] = Array.from(
      { length: 49 },
      (): (RiskLevel | null)[] => [0, 1],
    );

    const inRange = getHeatmapHorizonState(
      { frames, beyond_horizon_from_hour: null, warnings: [] },
      12,
    );
    expect(inRange.sliderMaxHour).toBe(48);
    expect(inRange.hasClampedHours).toBe(false);
    expect(inRange.isCurrentBeyondHorizon).toBe(false);
    expect(inRange.horizonNotice).toBeNull();

    const nearLimit = getHeatmapHorizonState(
      { frames, beyond_horizon_from_hour: 18, warnings: [] },
      17,
    );
    expect(nearLimit.sliderMaxHour).toBe(17);
    expect(nearLimit.hasClampedHours).toBe(true);
    expect(nearLimit.isCurrentBeyondHorizon).toBe(false);
    expect(nearLimit.horizonNotice).toContain('Slider limited to 0–17h');

    const pastLimit = getHeatmapHorizonState(
      { frames, beyond_horizon_from_hour: 18, warnings: [] },
      18,
    );
    expect(pastLimit.isCurrentBeyondHorizon).toBe(true);

    const allBeyond = getHeatmapHorizonState(
      { frames, beyond_horizon_from_hour: 0, warnings: [] },
      0,
    );
    expect(allBeyond.sliderMaxHour).toBe(0);
    expect(allBeyond.isCurrentBeyondHorizon).toBe(true);
    expect(allBeyond.horizonNotice).toContain('beyond 16-day forecast horizon');

    const labeledBeyond = formatHeatmapHourLabel(
      '2026-12-10T12:00:00Z',
      20,
      48,
      'UTC',
      true,
    );
    expect(labeledBeyond.dateTimeText).toContain('(beyond forecast horizon)');
    expect(labeledBeyond.ariaValueText).toContain('beyond forecast horizon');
  });
});
