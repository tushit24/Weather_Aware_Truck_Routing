import { afterEach, describe, expect, it, vi } from 'vitest';
import type { AnalyzeResponse, HeatmapResponse } from '../api/client';
import {
  assessCheckpointClient,
  clearClientWeatherCacheForTests,
  hydrateAnalysisFromOpenMeteo,
  hydrateHeatmapFromOpenMeteo,
  lookupWeatherAtTimestamp,
} from './weatherFallback';

describe('weatherFallback risk and hydration', () => {
  const originalFetch = globalThis.fetch;

  afterEach(() => {
    clearClientWeatherCacheForTests();
    globalThis.fetch = originalFetch;
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it('matches spec thresholds and load-escalation rules', () => {
    expect(assessCheckpointClient(24.9, 0.09, 0.49, 40000).level).toBe(0);
    expect(assessCheckpointClient(44.9, 0, 0, 40000).level).toBe(2);
    expect(assessCheckpointClient(44.9, 0, 0, 40001).level).toBe(3);
    expect(assessCheckpointClient(45.0, 0, 0, 30000).level).toBe(3);
    expect(assessCheckpointClient(45.0, 0, 0, 30001).level).toBe(4);
    expect(assessCheckpointClient(55.0, 0, 0, 0).level).toBe(4);
    expect(assessCheckpointClient(10.0, 1.0, 0, 10000).level).toBe(3);
    expect(assessCheckpointClient(10.0, 1.01, 0, 10000).level).toBe(4);
    expect(assessCheckpointClient(10.0, 0, 3.0, 10000).level).toBe(3);
    expect(assessCheckpointClient(10.0, 0, 3.01, 10000).level).toBe(4);
  });

  it('linearly interpolates wind and uses covering hour for precipitation', () => {
    const t0 = 1_796_860_800; // exact hour UTC
    const series = {
      times: [t0, t0 + 3600],
      values: [
        { wind_mph: 20, rain_in_hr: 0.0, snow_in_hr: 0.0 },
        { wind_mph: 40, rain_in_hr: 0.6, snow_in_hr: 1.5 },
      ],
    };

    const exact = lookupWeatherAtTimestamp(series, t0);
    expect(exact.beyondHorizon).toBe(false);
    expect(exact.weather?.wind_mph).toBe(20);
    expect(exact.weather?.rain_in_hr).toBe(0);

    const mid = lookupWeatherAtTimestamp(series, t0 + 1800);
    expect(mid.beyondHorizon).toBe(false);
    expect(mid.weather?.wind_mph).toBeCloseTo(30, 5);
    expect(mid.weather?.rain_in_hr).toBe(0.6);
    expect(mid.weather?.snow_in_hr).toBe(1.5);

    const past = lookupWeatherAtTimestamp(series, t0 + 7200);
    expect(past.beyondHorizon).toBe(true);
    expect(past.weather?.wind_mph).toBe(40);
  });

  it('hydrates weather_available=false analysis and heatmap from Open-Meteo', async () => {
    const t0Iso = '2026-12-10T12:00:00Z';
    const t0Sec = Math.floor(Date.parse(t0Iso) / 1000);

    globalThis.fetch = vi.fn().mockImplementation(
      async () =>
        new Response(
          JSON.stringify([
            {
              hourly_units: { snowfall: 'inch' },
              hourly: {
                time: [t0Sec, t0Sec + 3600],
                wind_speed_10m: [42.0, 42.0],
                rain: [0.0, 0.0],
                showers: [0.0, 0.0],
                snowfall: [0.0, 0.0],
              },
            },
            {
              hourly_units: { snowfall: 'inch' },
              hourly: {
                time: [t0Sec, t0Sec + 3600],
                wind_speed_10m: [15.0, 15.0],
                rain: [0.0, 0.0],
                showers: [0.0, 0.0],
                snowfall: [0.0, 0.0],
              },
            },
          ]),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        ),
    ) as typeof fetch;

    const unavailableAnalysis: AnalyzeResponse = {
      route_set_id: 'rs-1',
      effective_departure: t0Iso,
      weather_available: false,
      warnings: [
        'Weather forecast is temporarily unavailable; showing routes without weather risk scoring.',
      ],
      recommended_route_id: 'route-1',
      recommendation_reason: 'Weather unavailable',
      routes: [
        {
          id: 'route-1',
          summary: 'I-80',
          label: 'Fastest · via I-80',
          geometry: [
            [-87.63, 41.88],
            [-90.0, 41.5],
          ],
          distance_miles: 100,
          duration_seconds: 5000,
          summary_stats: null,
          checkpoints: [
            {
              lat: 41.88,
              lng: -87.63,
              mile: 0,
              weight_miles: 100,
              eta: t0Iso,
              weather: null,
              risk_level: null,
              risk_label: null,
              reasons: [],
            },
          ],
        },
        {
          id: 'route-2',
          summary: 'I-88',
          label: 'via I-88',
          geometry: [
            [-87.63, 41.88],
            [-90.0, 41.5],
          ],
          distance_miles: 110,
          duration_seconds: 5600,
          summary_stats: null,
          checkpoints: [
            {
              lat: 41.5,
              lng: -90.0,
              mile: 0,
              weight_miles: 110,
              eta: t0Iso,
              weather: null,
              risk_level: null,
              risk_label: null,
              reasons: [],
            },
          ],
        },
      ],
    };

    const hydrated = await hydrateAnalysisFromOpenMeteo(
      unavailableAnalysis,
      45_000,
    );
    expect(hydrated.weather_available).toBe(true);
    expect(hydrated.routes[0].checkpoints[0].risk_level).toBe(3); // 42 mph + 45k lb -> Severe
    expect(hydrated.recommended_route_id).toBe('route-2');

    const unavailableHeatmap: HeatmapResponse = {
      route_set_id: 'rs-1',
      start_time: t0Iso,
      effective_departure: t0Iso,
      timing_note: 'test',
      hours: 2,
      point_count: 2,
      points: [
        [41.88, -87.63],
        [41.5, -90.0],
      ],
      frames: [
        [null, null],
        [null, null],
      ],
      warnings: ['Partial weather failure: Open-Meteo returned HTTP 429.'],
      weather_available: false,
    };

    const hydratedHeatmap = await hydrateHeatmapFromOpenMeteo(
      unavailableHeatmap,
      45_000,
    );
    expect(hydratedHeatmap.weather_available).toBe(true);
    expect(hydratedHeatmap.frames[0]).toEqual([3, 0]);
    expect(hydratedHeatmap.condition_frames?.wind[0]).toEqual([3, 0]);
    expect(hydratedHeatmap.warnings).not.toContain(
      'Partial weather failure: Open-Meteo returned HTTP 429.',
    );
  });

  it('retries once cleanly when Open-Meteo returns transient HTTP 429', async () => {
    vi.useFakeTimers();
    const t0Iso = '2026-12-10T12:00:00Z';
    const t0Sec = Math.floor(Date.parse(t0Iso) / 1000);

    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(new Response('rate limited', { status: 429 }))
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            hourly_units: { snowfall: 'inch' },
            hourly: {
              time: [t0Sec],
              wind_speed_10m: [26.0],
              rain: [0.0],
              showers: [0.0],
              snowfall: [0.0],
            },
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        ),
      );
    globalThis.fetch = fetchMock as typeof fetch;

    const unavailable: AnalyzeResponse = {
      route_set_id: 'rs-retry',
      effective_departure: t0Iso,
      weather_available: false,
      warnings: [],
      recommended_route_id: 'route-1',
      recommendation_reason: 'Weather unavailable',
      routes: [
        {
          id: 'route-1',
          summary: 'I-80',
          label: 'Fastest · via I-80',
          geometry: [
            [-87.63, 41.88],
            [-88.0, 41.8],
          ],
          distance_miles: 50,
          duration_seconds: 3000,
          summary_stats: null,
          checkpoints: [
            {
              lat: 41.88,
              lng: -87.63,
              mile: 0,
              weight_miles: 50,
              eta: t0Iso,
              weather: null,
              risk_level: null,
              risk_label: null,
              reasons: [],
            },
          ],
        },
      ],
    };

    const promise = hydrateAnalysisFromOpenMeteo(unavailable, 40_000);
    await vi.advanceTimersByTimeAsync(1500);
    const hydrated = await promise;

    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(hydrated.weather_available).toBe(true);
    expect(hydrated.routes[0].checkpoints[0].risk_level).toBe(1);
  });
});
