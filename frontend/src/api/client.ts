const RAW_BASE_URL =
  import.meta.env.VITE_API_BASE_URL || 'http://localhost:8000';

export const API_BASE_URL = RAW_BASE_URL.replace(/\/+$/, '');

export interface Place {
  name: string;
  lat: number;
  lng: number;
}

export interface GeocodeResponse {
  results: Place[];
}

export type SamplingInterval = 'auto' | 10 | 25 | 50;

export type RiskLevel = 0 | 1 | 2 | 3 | 4;

export interface CheckpointWeather {
  wind_mph: number;
  rain_in_hr: number;
  snow_in_hr: number;
}

export interface AnalyzeCheckpoint {
  lat: number;
  lng: number;
  mile: number;
  weight_miles: number;
  eta: string;
  weather: CheckpointWeather | null;
  risk_level: RiskLevel | null;
  risk_label: string | null;
  wind_level?: RiskLevel;
  base_wind_level?: RiskLevel;
  rain_level?: RiskLevel;
  snow_level?: RiskLevel;
  reasons: string[];
}

export interface RouteSummaryStats {
  no_travel_miles: number;
  severe_miles: number;
  high_miles: number;
  moderate_miles: number;
  low_miles: number;
  avg_risk: number;
  max_risk_level: RiskLevel;
  max_risk_label: string;
}

export interface AnalyzeRoute {
  id: string;
  summary: string;
  label: string;
  geometry: [number, number][];
  distance_miles: number;
  duration_seconds: number;
  summary_stats: RouteSummaryStats | null;
  checkpoints: AnalyzeCheckpoint[];
}

export interface AnalyzeRequest {
  origin: Place | string;
  destination: Place | string;
  departure: string;
  load_lb: number;
  interval: SamplingInterval;
}

export interface AnalyzeResponse {
  route_set_id: string | null;
  effective_departure: string | null;
  weather_available: boolean;
  warnings: string[];
  recommended_route_id: string;
  recommendation_reason: string;
  routes: AnalyzeRoute[];
}

export type HeatmapCondition = 'overall' | 'wind' | 'rain' | 'snow';

export interface HeatmapConditionFrames {
  wind: (RiskLevel | null)[][];
  rain: (RiskLevel | null)[][];
  snow: (RiskLevel | null)[][];
}

export interface HeatmapRequest {
  route_set_id?: string | null;
  origin?: Place | string;
  destination?: Place | string;
  departure: string;
  load_lb: number;
}

export interface HeatmapResponse {
  route_set_id: string;
  start_time: string;
  effective_departure: string;
  timing_note: string;
  hours: number;
  point_count: number;
  points: [number, number][]; // [lat, lng]
  frames: (RiskLevel | null)[][];
  condition_frames?: HeatmapConditionFrames;
  warnings: string[];
  weather_available: boolean;
  beyond_horizon_from_hour?: number | null;
}

export interface ApiErrorPayload {
  error?: {
    code?: string;
    message?: string;
  };
}

export class ApiClientError extends Error {
  readonly code: string;
  readonly status: number;

  constructor(message: string, code = 'api_error', status = 500) {
    super(message);
    this.name = 'ApiClientError';
    this.code = code;
    this.status = status;
  }
}

async function parseErrorResponse(response: Response): Promise<ApiClientError> {
  if (response.status === 429) {
    try {
      const data = (await response.json()) as ApiErrorPayload;
      const message =
        data?.error?.message ||
        'Too many requests. Please wait a moment and try again.';
      return new ApiClientError(
        message,
        data?.error?.code || 'rate_limit_exceeded',
        429,
      );
    } catch {
      return new ApiClientError(
        'Too many requests. Please wait a moment and try again.',
        'rate_limit_exceeded',
        429,
      );
    }
  }
  try {
    const data = (await response.json()) as ApiErrorPayload;
    const message =
      data?.error?.message || `Request failed with status ${response.status}.`;
    const code = data?.error?.code || 'http_error';
    return new ApiClientError(message, code, response.status);
  } catch {
    return new ApiClientError(
      `Request failed with status ${response.status}.`,
      'http_error',
      response.status,
    );
  }
}

export const REQUEST_TIMEOUT_MS = 90_000;
export const WARMUP_TIMEOUT_MS = 70_000;

function sleepWithAbort(ms: number, signal?: AbortSignal): Promise<void> {
  if (signal?.aborted) {
    return Promise.reject(new DOMException('Aborted', 'AbortError'));
  }
  return new Promise((resolve, reject) => {
    const id = globalThis.setTimeout(() => {
      signal?.removeEventListener('abort', onAbort);
      resolve();
    }, ms);
    const onAbort = () => {
      globalThis.clearTimeout(id);
      reject(new DOMException('Aborted', 'AbortError'));
    };
    signal?.addEventListener('abort', onAbort, { once: true });
  });
}

async function fetchWithTimeoutAndRetry(
  url: string,
  init: RequestInit,
  options: {
    signal?: AbortSignal;
    timeoutMs?: number;
    maxNetworkRetries?: number;
    retryDelayMs?: number;
  } = {},
): Promise<Response> {
  const {
    signal: callerSignal,
    timeoutMs = REQUEST_TIMEOUT_MS,
    maxNetworkRetries = 1,
    retryDelayMs = 1000,
  } = options;

  for (let attempt = 0; attempt <= maxNetworkRetries; attempt += 1) {
    if (callerSignal?.aborted) {
      throw new DOMException('Aborted', 'AbortError');
    }

    const attemptController = new AbortController();
    let timedOut = false;
    const onCallerAbort = () => attemptController.abort();
    callerSignal?.addEventListener('abort', onCallerAbort, { once: true });

    const timerId = globalThis.setTimeout(() => {
      timedOut = true;
      attemptController.abort();
    }, timeoutMs);

    try {
      return await fetch(url, {
        ...init,
        signal: attemptController.signal,
      });
    } catch (err) {
      if (callerSignal?.aborted) {
        throw err;
      }
      if (timedOut) {
        throw new ApiClientError(
          'Request timed out while waiting for the backend. Please try again.',
          'request_timeout',
          504,
        );
      }
      if (attempt < maxNetworkRetries) {
        await sleepWithAbort(retryDelayMs, callerSignal);
        continue;
      }
      throw new ApiClientError(
        'Network error reaching the backend. If it is waking from sleep, wait a moment and try again.',
        'network_error',
        0,
      );
    } finally {
      globalThis.clearTimeout(timerId);
      callerSignal?.removeEventListener('abort', onCallerAbort);
    }
  }

  throw new ApiClientError('Request failed unexpectedly.', 'network_error', 0);
}

export async function warmUpHealth(signal?: AbortSignal): Promise<boolean> {
  try {
    const response = await fetchWithTimeoutAndRetry(
      `${API_BASE_URL}/api/health`,
      { method: 'GET' },
      {
        signal,
        timeoutMs: WARMUP_TIMEOUT_MS,
        maxNetworkRetries: 1,
        retryDelayMs: 1500,
      },
    );
    return response.ok;
  } catch {
    return false;
  }
}

export async function fetchGeocode(
  query: string,
  signal?: AbortSignal,
): Promise<Place[]> {
  const url = `${API_BASE_URL}/api/geocode?q=${encodeURIComponent(query.trim())}`;
  const response = await fetch(url, {
    method: 'GET',
    signal,
  });

  if (!response.ok) {
    throw await parseErrorResponse(response);
  }

  const data = (await response.json()) as GeocodeResponse;
  return data.results ?? [];
}

export async function analyzeTrip(
  payload: AnalyzeRequest,
  signal?: AbortSignal,
  timeoutMs = REQUEST_TIMEOUT_MS,
): Promise<AnalyzeResponse> {
  const response = await fetchWithTimeoutAndRetry(
    `${API_BASE_URL}/api/analyze`,
    {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify(payload),
    },
    { signal, timeoutMs, maxNetworkRetries: 1 },
  );

  if (!response.ok) {
    throw await parseErrorResponse(response);
  }

  return (await response.json()) as AnalyzeResponse;
}

export async function fetchHeatmap(
  payload: HeatmapRequest,
  signal?: AbortSignal,
  timeoutMs = REQUEST_TIMEOUT_MS,
): Promise<HeatmapResponse> {
  const response = await fetchWithTimeoutAndRetry(
    `${API_BASE_URL}/api/heatmap`,
    {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify(payload),
    },
    { signal, timeoutMs, maxNetworkRetries: 1 },
  );

  if (!response.ok) {
    throw await parseErrorResponse(response);
  }

  return (await response.json()) as HeatmapResponse;
}
