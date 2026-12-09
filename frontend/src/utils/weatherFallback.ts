import type {
  AnalyzeCheckpoint,
  AnalyzeResponse,
  AnalyzeRoute,
  CheckpointWeather,
  HeatmapResponse,
  RiskLevel,
  RouteSummaryStats,
} from '../api/client';

const OPEN_METEO_URL = 'https://api.open-meteo.com/v1/forecast';
const OPEN_METEO_BATCH_SIZE = 50;
const OPEN_METEO_FORECAST_DAYS = 16;
const CM_PER_INCH = 2.54;
const REQUEST_TIMEOUT_MS = 25_000;
const CHUNK_SPACING_MS = 200;
const RETRY_DELAYS_MS = [1200, 2400] as const;

// Global queue ensuring strictly 1 concurrent Open-Meteo call from the browser
let openMeteoQueue: Promise<void> = Promise.resolve();
const clientWeatherCache = new Map<
  string,
  { expiresAt: number; series: WeatherSeries }
>();
const CLIENT_CACHE_TTL_MS = 15 * 60_000;

const RISK_LABELS: Record<RiskLevel, string> = {
  0: 'Low',
  1: 'Moderate',
  2: 'High',
  3: 'Severe',
  4: 'No Travel',
};

export interface WeatherSeries {
  times: number[]; // UTC unix timestamps (seconds)
  values: CheckpointWeather[];
}

export interface CheckpointAssessmentResult {
  level: RiskLevel;
  wind: RiskLevel;
  baseWind: RiskLevel;
  rain: RiskLevel;
  snow: RiskLevel;
  reasons: string[];
}

export function classifyWind(windMph: number): RiskLevel {
  if (windMph < 25) return 0;
  if (windMph < 35) return 1;
  if (windMph < 45) return 2;
  if (windMph < 55) return 3;
  return 4;
}

export function classifyRain(rainInHr: number): RiskLevel {
  if (rainInHr < 0.1) return 0;
  if (rainInHr < 0.25) return 1;
  if (rainInHr < 0.5) return 2;
  if (rainInHr <= 1.0) return 3;
  return 4;
}

export function classifySnow(snowInHr: number): RiskLevel {
  if (snowInHr < 0.5) return 0;
  if (snowInHr < 1.0) return 1;
  if (snowInHr < 2.0) return 2;
  if (snowInHr <= 3.0) return 3;
  return 4;
}

export function assessCheckpointClient(
  windMph: number,
  rainInHr: number,
  snowInHr: number,
  loadLb: number,
): CheckpointAssessmentResult {
  const baseWind = classifyWind(windMph);
  const rainLevel = classifyRain(rainInHr);
  const snowLevel = classifySnow(snowInHr);

  let windLevel = baseWind;
  const reasons: string[] = [];

  if (windMph >= 55) {
    windLevel = 4;
    reasons.push(
      `Wind ${windMph.toFixed(1)} mph (>= 55 mph): No Travel for any load`,
    );
  } else if (windMph >= 45 && windMph < 55 && loadLb > 30_000) {
    windLevel = 4;
    reasons.push(
      `Wind ${windMph.toFixed(1)} mph (base ${RISK_LABELS[baseWind]}) escalated to No Travel for load ${loadLb.toLocaleString('en-US')} lb (> 30,000 lb)`,
    );
  } else if (windMph >= 35 && windMph < 45 && loadLb > 40_000) {
    windLevel = Math.max(baseWind, 3) as RiskLevel;
    reasons.push(
      `Wind ${windMph.toFixed(1)} mph (base ${RISK_LABELS[baseWind]}) escalated to Severe for load ${loadLb.toLocaleString('en-US')} lb (> 40,000 lb)`,
    );
  } else if (windLevel > 0) {
    reasons.push(`Wind ${windMph.toFixed(1)} mph: ${RISK_LABELS[windLevel]}`);
  }

  if (rainLevel > 0) {
    reasons.push(
      `Rain ${rainInHr.toFixed(2)} in/hr: ${RISK_LABELS[rainLevel]}`,
    );
  }
  if (snowLevel > 0) {
    reasons.push(
      `Snow ${snowInHr.toFixed(2)} in/hr: ${RISK_LABELS[snowLevel]}`,
    );
  }

  const level = Math.max(windLevel, rainLevel, snowLevel) as RiskLevel;
  return {
    level,
    wind: windLevel,
    baseWind,
    rain: rainLevel,
    snow: snowLevel,
    reasons,
  };
}

export function roundCoordKey(lat: number, lng: number): string {
  return `${lat.toFixed(2)},${lng.toFixed(2)}`;
}

export function lookupWeatherAtTimestamp(
  series: WeatherSeries | undefined,
  etaSeconds: number,
): { weather: CheckpointWeather | null; beyondHorizon: boolean } {
  if (!series || series.times.length === 0) {
    return { weather: null, beyondHorizon: false };
  }

  const { times, values } = series;
  const floorHour = Math.floor(etaSeconds / 3600) * 3600;
  const alpha = (etaSeconds - floorHour) / 3600;
  const ceilHour = alpha === 0 ? floorHour : floorHour + 3600;

  if (etaSeconds > times[times.length - 1]) {
    return { weather: values[values.length - 1], beyondHorizon: true };
  }

  const idx0 = times.indexOf(floorHour);
  const idx1 = ceilHour === floorHour ? idx0 : times.indexOf(ceilHour);
  if (idx0 === -1 || idx1 === -1) {
    // Fallback to nearest bracketing point in series if hourly step matches
    const lastIdx = times.length - 1;
    if (floorHour >= times[lastIdx]) {
      return { weather: values[lastIdx], beyondHorizon: true };
    }
    return { weather: null, beyondHorizon: false };
  }

  const w0 = values[idx0];
  const w1 = values[idx1];
  if (alpha === 0 || ceilHour === floorHour) {
    return { weather: w0, beyondHorizon: false };
  }

  return {
    weather: {
      wind_mph: w0.wind_mph + alpha * (w1.wind_mph - w0.wind_mph),
      rain_in_hr: w1.rain_in_hr,
      snow_in_hr: w1.snow_in_hr,
    },
    beyondHorizon: false,
  };
}

function computeDateWindow(timestampsSec: number[]): {
  startDate: string;
  endDate: string;
} {
  const nowSec = Math.floor(Date.now() / 1000);
  const todayUtc = new Date(Math.floor(nowSec / 86400) * 86400 * 1000);
  const minAllowed = new Date(todayUtc.getTime() - 86400 * 1000);
  const maxAllowed = new Date(
    todayUtc.getTime() + (OPEN_METEO_FORECAST_DAYS - 1) * 86400 * 1000,
  );

  const minReq = new Date(Math.min(...timestampsSec) * 1000);
  const maxReq = new Date(Math.max(...timestampsSec) * 1000);

  const clampedStart = new Date(
    Math.max(
      minAllowed.getTime(),
      Math.min(minReq.getTime(), maxAllowed.getTime()),
    ),
  );
  const clampedEnd = new Date(
    Math.max(
      clampedStart.getTime(),
      Math.min(maxReq.getTime(), maxAllowed.getTime()),
    ),
  );

  return {
    startDate: clampedStart.toISOString().slice(0, 10),
    endDate: clampedEnd.toISOString().slice(0, 10),
  };
}

interface RawOpenMeteoEntry {
  hourly_units?: { snowfall?: string };
  hourly?: {
    time?: number[];
    wind_speed_10m?: (number | null)[];
    rain?: (number | null)[];
    showers?: (number | null)[];
    snowfall?: (number | null)[];
  };
}

function delayWithAbort(ms: number, signal?: AbortSignal): Promise<void> {
  if (ms <= 0) return Promise.resolve();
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

function enqueueOpenMeteo<T>(task: () => Promise<T>): Promise<T> {
  const run = openMeteoQueue.then(task, task);
  openMeteoQueue = run.then(
    () => undefined,
    () => undefined,
  );
  return run;
}

export function clearClientWeatherCacheForTests(): void {
  clientWeatherCache.clear();
}

async function fetchOpenMeteoChunk(
  coords: { key: string; lat: number; lng: number }[],
  startDate: string,
  endDate: string,
  signal?: AbortSignal,
): Promise<Map<string, WeatherSeries>> {
  const params = new URLSearchParams({
    latitude: coords.map((c) => c.lat.toFixed(2)).join(','),
    longitude: coords.map((c) => c.lng.toFixed(2)).join(','),
    hourly: 'wind_speed_10m,rain,showers,snowfall',
    wind_speed_unit: 'mph',
    precipitation_unit: 'inch',
    timeformat: 'unixtime',
    timezone: 'UTC',
    start_date: startDate,
    end_date: endDate,
  });

  for (let attempt = 0; attempt <= RETRY_DELAYS_MS.length; attempt += 1) {
    if (signal?.aborted) {
      throw new DOMException('Aborted', 'AbortError');
    }

    const controller = new AbortController();
    const onCallerAbort = () => controller.abort();
    signal?.addEventListener('abort', onCallerAbort, { once: true });
    const timerId = globalThis.setTimeout(
      () => controller.abort(),
      REQUEST_TIMEOUT_MS,
    );

    try {
      const resp = await fetch(`${OPEN_METEO_URL}?${params.toString()}`, {
        method: 'GET',
        signal: controller.signal,
      });

      if (resp.status === 429 || resp.status >= 500) {
        if (attempt < RETRY_DELAYS_MS.length) {
          await delayWithAbort(RETRY_DELAYS_MS[attempt], signal);
          continue;
        }
        throw new Error(`Open-Meteo returned HTTP ${resp.status}.`);
      }

      if (!resp.ok) {
        throw new Error(`Open-Meteo returned HTTP ${resp.status}.`);
      }

      const raw = (await resp.json()) as
        RawOpenMeteoEntry | RawOpenMeteoEntry[];
      const entries = Array.isArray(raw) ? raw : [raw];
      const result = new Map<string, WeatherSeries>();

      coords.forEach((coord, idx) => {
        const entry = entries[idx];
        const hourly = entry?.hourly;
        if (!hourly?.time) return;
        const snowDivisor =
          entry?.hourly_units?.snowfall === 'cm' ? CM_PER_INCH : 1.0;

        const times = hourly.time;
        const winds = hourly.wind_speed_10m ?? [];
        const rains = hourly.rain ?? [];
        const showers = hourly.showers ?? [];
        const snows = hourly.snowfall ?? [];

        const values: CheckpointWeather[] = times.map((_, i) => ({
          wind_mph: Math.max(0, Number(winds[i] ?? 0)),
          rain_in_hr: Math.max(
            0,
            Number(rains[i] ?? 0) + Number(showers[i] ?? 0),
          ),
          snow_in_hr: Math.max(0, Number(snows[i] ?? 0) / snowDivisor),
        }));

        result.set(coord.key, { times, values });
      });

      return result;
    } catch (err) {
      if (signal?.aborted) {
        throw err;
      }
      if (attempt < RETRY_DELAYS_MS.length) {
        await delayWithAbort(RETRY_DELAYS_MS[attempt], signal);
        continue;
      }
      throw err;
    } finally {
      globalThis.clearTimeout(timerId);
      signal?.removeEventListener('abort', onCallerAbort);
    }
  }

  return new Map();
}

async function fetchOpenMeteoSeriesMap(
  rawPoints: { lat: number; lng: number }[],
  timestampsSec: number[],
  signal?: AbortSignal,
): Promise<Map<string, WeatherSeries>> {
  const uniqueMap = new Map<
    string,
    { key: string; lat: number; lng: number }
  >();
  for (const pt of rawPoints) {
    const lat = Number(pt.lat.toFixed(2));
    const lng = Number(pt.lng.toFixed(2));
    const key = roundCoordKey(lat, lng);
    if (!uniqueMap.has(key)) {
      uniqueMap.set(key, { key, lat, lng });
    }
  }

  const allCoords = Array.from(uniqueMap.values());
  if (allCoords.length === 0 || timestampsSec.length === 0) {
    return new Map();
  }

  const { startDate, endDate } = computeDateWindow(timestampsSec);
  const now = Date.now();
  const combined = new Map<string, WeatherSeries>();
  const missingCoords: { key: string; lat: number; lng: number }[] = [];

  for (const coord of allCoords) {
    const cacheId = `${coord.key}|${startDate}|${endDate}`;
    const hit = clientWeatherCache.get(cacheId);
    if (hit && hit.expiresAt > now) {
      combined.set(coord.key, hit.series);
    } else {
      missingCoords.push(coord);
    }
  }

  if (missingCoords.length === 0) {
    return combined;
  }

  const chunks: { key: string; lat: number; lng: number }[][] = [];
  for (let i = 0; i < missingCoords.length; i += OPEN_METEO_BATCH_SIZE) {
    chunks.push(missingCoords.slice(i, i + OPEN_METEO_BATCH_SIZE));
  }

  for (let i = 0; i < chunks.length; i += 1) {
    if (signal?.aborted) {
      throw new DOMException('Aborted', 'AbortError');
    }
    const chunk = chunks[i];
    try {
      const part = await enqueueOpenMeteo(async () => {
        const res = await fetchOpenMeteoChunk(
          chunk,
          startDate,
          endDate,
          signal,
        );
        if (i + 1 < chunks.length) {
          await delayWithAbort(CHUNK_SPACING_MS, signal);
        }
        return res;
      });
      const expiresAt = Date.now() + CLIENT_CACHE_TTL_MS;
      part.forEach((v, k) => {
        combined.set(k, v);
        clientWeatherCache.set(`${k}|${startDate}|${endDate}`, {
          expiresAt,
          series: v,
        });
      });
    } catch (err) {
      if (signal?.aborted) {
        throw err;
      }
      // Continue remaining chunks so partial weather still hydrates cleanly
    }
  }

  return combined;
}

function summarizeRouteStats(
  checkpoints: AnalyzeCheckpoint[],
): RouteSummaryStats {
  const bucket: Record<RiskLevel, number> = { 0: 0, 1: 0, 2: 0, 3: 0, 4: 0 };
  let weightedSum = 0;
  let totalWeight = 0;
  let maxRisk: RiskLevel = 0;

  for (const cp of checkpoints) {
    const lvl = cp.risk_level ?? 0;
    const w = cp.weight_miles ?? 0;
    bucket[lvl] += w;
    weightedSum += w * lvl;
    totalWeight += w;
    if (lvl > maxRisk) maxRisk = lvl;
  }

  const avgRisk = totalWeight > 0 ? weightedSum / totalWeight : 0;
  return {
    no_travel_miles: Number(bucket[4].toFixed(2)),
    severe_miles: Number(bucket[3].toFixed(2)),
    high_miles: Number(bucket[2].toFixed(2)),
    moderate_miles: Number(bucket[1].toFixed(2)),
    low_miles: Number(bucket[0].toFixed(2)),
    avg_risk: Number(avgRisk.toFixed(4)),
    max_risk_level: maxRisk,
    max_risk_label: RISK_LABELS[maxRisk],
  };
}

function compareRanking(a: AnalyzeRoute, b: AnalyzeRoute): number {
  const sa = a.summary_stats;
  const sb = b.summary_stats;
  if (!sa || !sb) return a.duration_seconds - b.duration_seconds;

  const ka = [
    Math.round(sa.no_travel_miles * 10) / 10,
    Math.round(sa.severe_miles * 10) / 10,
    Math.round(sa.high_miles * 10) / 10,
    Math.round(sa.avg_risk * 100) / 100,
    a.duration_seconds,
  ];
  const kb = [
    Math.round(sb.no_travel_miles * 10) / 10,
    Math.round(sb.severe_miles * 10) / 10,
    Math.round(sb.high_miles * 10) / 10,
    Math.round(sb.avg_risk * 100) / 100,
    b.duration_seconds,
  ];

  for (let i = 0; i < ka.length; i += 1) {
    if (ka[i] !== kb[i]) return ka[i] - kb[i];
  }
  return 0;
}

function buildFallbackRecommendationReason(routes: AnalyzeRoute[]): {
  recommendedRouteId: string;
  reason: string;
} {
  if (routes.length === 0) {
    return { recommendedRouteId: '', reason: 'No routes available.' };
  }

  const sorted = [...routes].sort(compareRanking);
  const best = sorted[0];
  const allLow = routes.every(
    (r) =>
      r.summary_stats &&
      r.summary_stats.max_risk_level === 0 &&
      r.summary_stats.avg_risk === 0,
  );
  if (allLow) {
    return {
      recommendedRouteId: best.id,
      reason: 'All routes are Low risk; the fastest route is recommended.',
    };
  }

  const allNoTravel = routes.every(
    (r) => (r.summary_stats?.no_travel_miles ?? 0) > 0,
  );
  const prefix = allNoTravel
    ? 'All routes encounter No Travel conditions; consider delaying departure. '
    : '';
  const bestName = best.id.replace('route-', 'Route ');
  const stats = best.summary_stats;
  return {
    recommendedRouteId: best.id,
    reason: `${prefix}Recommended ${bestName} (${best.summary}) with ${stats?.no_travel_miles.toFixed(1) ?? '0.0'} mi No Travel, ${stats?.severe_miles.toFixed(1) ?? '0.0'} mi Severe, ${stats?.high_miles.toFixed(1) ?? '0.0'} mi High, and ${stats?.avg_risk.toFixed(2) ?? '0.00'} avg risk.`,
  };
}

/**
 * Hydrate an AnalysisResponse directly from Open-Meteo in the browser when
 * the backend could not fetch weather (e.g., Render shared IP 429).
 */
export async function hydrateAnalysisFromOpenMeteo(
  analysis: AnalyzeResponse,
  loadLb: number,
  signal?: AbortSignal,
): Promise<AnalyzeResponse> {
  const rawPoints: { lat: number; lng: number }[] = [];
  const timestamps: number[] = [];

  for (const route of analysis.routes) {
    for (const cp of route.checkpoints) {
      rawPoints.push({ lat: cp.lat, lng: cp.lng });
      const ms = Date.parse(cp.eta);
      if (!Number.isNaN(ms)) {
        timestamps.push(Math.floor(ms / 1000));
      }
    }
  }

  const seriesMap = await fetchOpenMeteoSeriesMap(
    rawPoints,
    timestamps,
    signal,
  );
  if (seriesMap.size === 0) {
    return analysis;
  }

  let clampedToHorizon = false;
  const hydratedRoutes: AnalyzeRoute[] = analysis.routes.map((route) => {
    const cps: AnalyzeCheckpoint[] = route.checkpoints.map((cp) => {
      const key = roundCoordKey(cp.lat, cp.lng);
      const etaSec = Math.floor(Date.parse(cp.eta) / 1000);
      const { weather, beyondHorizon } = lookupWeatherAtTimestamp(
        seriesMap.get(key),
        etaSec,
      );
      if (beyondHorizon) clampedToHorizon = true;
      if (!weather) return cp;

      const assessment = assessCheckpointClient(
        weather.wind_mph,
        weather.rain_in_hr,
        weather.snow_in_hr,
        loadLb,
      );
      return {
        ...cp,
        weather: {
          wind_mph: Number(weather.wind_mph.toFixed(2)),
          rain_in_hr: Number(weather.rain_in_hr.toFixed(3)),
          snow_in_hr: Number(weather.snow_in_hr.toFixed(3)),
        },
        risk_level: assessment.level,
        risk_label: RISK_LABELS[assessment.level],
        wind_level: assessment.wind,
        base_wind_level: assessment.baseWind,
        rain_level: assessment.rain,
        snow_level: assessment.snow,
        reasons: assessment.reasons,
      };
    });

    return {
      ...route,
      checkpoints: cps,
      summary_stats: summarizeRouteStats(cps),
    };
  });

  const { recommendedRouteId, reason } =
    buildFallbackRecommendationReason(hydratedRoutes);

  const filteredWarnings = analysis.warnings.filter(
    (w) =>
      !w.toLowerCase().includes('weather forecast is temporarily unavailable'),
  );
  if (clampedToHorizon) {
    filteredWarnings.push(
      'One or more checkpoints exceed the 16-day forecast horizon; latest available forecast hour was used.',
    );
  }
  filteredWarnings.push(
    'Live weather hydrated directly from Open-Meteo in browser.',
  );

  return {
    ...analysis,
    weather_available: true,
    routes: hydratedRoutes,
    recommended_route_id: recommendedRouteId,
    recommendation_reason: reason,
    warnings: filteredWarnings,
  };
}

/**
 * Hydrate a HeatmapResponse directly from Open-Meteo when the backend
 * returned partial or unavailable weather cells due to 429 limits.
 */
export async function hydrateHeatmapFromOpenMeteo(
  heatmap: HeatmapResponse,
  loadLb: number,
  signal?: AbortSignal,
): Promise<HeatmapResponse> {
  const startMs = Date.parse(heatmap.start_time);
  if (Number.isNaN(startMs) || heatmap.points.length === 0) {
    return heatmap;
  }

  const startSec = Math.floor(startMs / 1000);
  const frameTimes = Array.from(
    { length: heatmap.hours },
    (_, h) => startSec + h * 3600,
  );
  const rawPoints = heatmap.points.map(([lat, lng]) => ({ lat, lng }));

  const seriesMap = await fetchOpenMeteoSeriesMap(
    rawPoints,
    frameTimes,
    signal,
  );
  if (seriesMap.size === 0) {
    return heatmap;
  }

  let beyondHorizonFromHour: number | null = null;
  let availableCells = 0;

  const frames: (RiskLevel | null)[][] = [];
  const windFrames: (RiskLevel | null)[][] = [];
  const rainFrames: (RiskLevel | null)[][] = [];
  const snowFrames: (RiskLevel | null)[][] = [];

  frameTimes.forEach((ts, hIdx) => {
    const overallRow: (RiskLevel | null)[] = [];
    const windRow: (RiskLevel | null)[] = [];
    const rainRow: (RiskLevel | null)[] = [];
    const snowRow: (RiskLevel | null)[] = [];

    heatmap.points.forEach(([lat, lng], pIdx) => {
      const existingOverall = heatmap.frames[hIdx]?.[pIdx] ?? null;
      const existingWind = heatmap.condition_frames?.wind[hIdx]?.[pIdx] ?? null;
      const existingRain = heatmap.condition_frames?.rain[hIdx]?.[pIdx] ?? null;
      const existingSnow = heatmap.condition_frames?.snow[hIdx]?.[pIdx] ?? null;

      if (existingOverall !== null && existingWind !== null) {
        availableCells += 1;
        overallRow.push(existingOverall);
        windRow.push(existingWind);
        rainRow.push(existingRain ?? existingOverall);
        snowRow.push(existingSnow ?? existingOverall);
        return;
      }

      const key = roundCoordKey(lat, lng);
      const { weather, beyondHorizon } = lookupWeatherAtTimestamp(
        seriesMap.get(key),
        ts,
      );
      if (beyondHorizon && beyondHorizonFromHour === null) {
        beyondHorizonFromHour = hIdx;
      }

      if (!weather) {
        overallRow.push(existingOverall);
        windRow.push(existingWind);
        rainRow.push(existingRain);
        snowRow.push(existingSnow);
        if (existingOverall !== null) availableCells += 1;
        return;
      }

      availableCells += 1;
      const assessment = assessCheckpointClient(
        weather.wind_mph,
        weather.rain_in_hr,
        weather.snow_in_hr,
        loadLb,
      );
      overallRow.push(assessment.level);
      windRow.push(assessment.wind);
      rainRow.push(assessment.rain);
      snowRow.push(assessment.snow);
    });

    frames.push(overallRow);
    windFrames.push(windRow);
    rainFrames.push(rainRow);
    snowFrames.push(snowRow);
  });

  const filteredWarnings = heatmap.warnings.filter(
    (w) =>
      !w.toLowerCase().includes('open-meteo returned http 429') &&
      !w.toLowerCase().includes('partial weather failure'),
  );
  if (beyondHorizonFromHour !== null) {
    filteredWarnings.push(
      'One or more heatmap hours extended beyond the forecast horizon and used the latest available forecast hour.',
    );
  }

  return {
    ...heatmap,
    frames,
    condition_frames: {
      wind: windFrames,
      rain: rainFrames,
      snow: snowFrames,
    },
    warnings: filteredWarnings,
    weather_available: availableCells > 0,
    beyond_horizon_from_hour: beyondHorizonFromHour,
  };
}
