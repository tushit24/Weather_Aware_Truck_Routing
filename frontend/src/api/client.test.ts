import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  analyzeTrip,
  ApiClientError,
  fetchHeatmap,
  warmUpHealth,
} from './client';

const SAMPLE_ANALYZE_PAYLOAD = {
  origin: { name: 'Chicago, IL', lat: 41.88, lng: -87.63 },
  destination: { name: 'Denver, CO', lat: 39.74, lng: -104.99 },
  departure: '2026-12-10T12:00:00Z',
  load_lb: 40000,
  interval: 'auto' as const,
};

const SAMPLE_HEATMAP_PAYLOAD = {
  route_set_id: 'route-set-1',
  origin: { name: 'Chicago, IL', lat: 41.88, lng: -87.63 },
  destination: { name: 'Denver, CO', lat: 39.74, lng: -104.99 },
  departure: '2026-12-10T12:00:00Z',
  load_lb: 40000,
};

describe('API client timeout and network retry behavior', () => {
  const originalFetch = globalThis.fetch;

  afterEach(() => {
    globalThis.fetch = originalFetch;
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it('retries analyzeTrip once after a network TypeError and succeeds', async () => {
    vi.useFakeTimers();
    const fetchMock = vi
      .fn()
      .mockRejectedValueOnce(new TypeError('Failed to fetch'))
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            route_set_id: 'abc',
            effective_departure: '2026-12-10T12:00:00Z',
            weather_available: true,
            warnings: [],
            recommended_route_id: 'route-1',
            recommendation_reason: 'All routes are Low risk',
            routes: [],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        ),
      );
    globalThis.fetch = fetchMock as typeof fetch;

    const promise = analyzeTrip(SAMPLE_ANALYZE_PAYLOAD);
    await vi.advanceTimersByTimeAsync(1100);
    const res = await promise;

    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(res.route_set_id).toBe('abc');
  });

  it('retries fetchHeatmap once on network error and does not retry on HTTP 400', async () => {
    vi.useFakeTimers();
    const fetchMock = vi
      .fn()
      .mockRejectedValueOnce(new TypeError('Network lost'))
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            route_set_id: 'abc',
            start_time: '2026-12-10T12:00:00Z',
            effective_departure: '2026-12-10T12:00:00Z',
            timing_note: 'test',
            hours: 49,
            point_count: 1,
            points: [[41.88, -87.63]],
            frames: [[0]],
            warnings: [],
            weather_available: true,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        ),
      );
    globalThis.fetch = fetchMock as typeof fetch;

    const okPromise = fetchHeatmap(SAMPLE_HEATMAP_PAYLOAD);
    await vi.advanceTimersByTimeAsync(1100);
    const heatmapRes = await okPromise;
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(heatmapRes.hours).toBe(49);

    const httpErrorFetch = vi.fn().mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          error: { code: 'invalid_load', message: 'Bad load' },
        }),
        { status: 400, headers: { 'Content-Type': 'application/json' } },
      ),
    );
    globalThis.fetch = httpErrorFetch as typeof fetch;

    await expect(fetchHeatmap(SAMPLE_HEATMAP_PAYLOAD)).rejects.toMatchObject({
      name: 'ApiClientError',
      code: 'invalid_load',
      status: 400,
    });
    expect(httpErrorFetch).toHaveBeenCalledTimes(1);
  });

  it('aborts and throws timeout ApiClientError when exceeding configured timeout', async () => {
    vi.useFakeTimers();
    globalThis.fetch = vi.fn((_url, init) => {
      return new Promise<Response>((_resolve, reject) => {
        init?.signal?.addEventListener('abort', () => {
          reject(new DOMException('The operation was aborted', 'AbortError'));
        });
      });
    }) as typeof fetch;

    const promise = analyzeTrip(SAMPLE_ANALYZE_PAYLOAD, undefined, 5000);
    const assertion = expect(promise).rejects.toBeInstanceOf(ApiClientError);
    await vi.advanceTimersByTimeAsync(5100);
    await assertion;
  });

  it('warmUpHealth returns true when healthy and false without throwing on failure', async () => {
    vi.useFakeTimers();
    globalThis.fetch = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ status: 'ok' }), { status: 200 }),
      ) as typeof fetch;
    expect(await warmUpHealth()).toBe(true);

    globalThis.fetch = vi
      .fn()
      .mockRejectedValue(new TypeError('offline')) as typeof fetch;
    const failPromise = warmUpHealth();
    await vi.advanceTimersByTimeAsync(2000);
    expect(await failPromise).toBe(false);
  });
});
