import type {
  HeatmapCondition,
  HeatmapResponse,
  RiskLevel,
} from '../api/client';

export interface HeatmapPointGeometry {
  type: 'Point';
  coordinates: [number, number]; // [lng, lat]
}

export interface HeatmapFeature {
  type: 'Feature';
  id: number;
  geometry: HeatmapPointGeometry;
  properties: {
    risk: number;
  };
}

export interface HeatmapFeatureCollection {
  type: 'FeatureCollection';
  features: HeatmapFeature[];
}

/**
 * Build the base GeoJSON FeatureCollection once from backend [lat, lng] points.
 * Stable feature ordering and numeric ids let per-frame updates reuse geometry
 * objects without reallocating coordinate arrays.
 */
export function buildBaseHeatmapCollection(
  points: [number, number][],
): HeatmapFeatureCollection {
  return {
    type: 'FeatureCollection',
    features: points.map(([lat, lng], index) => ({
      type: 'Feature',
      id: index,
      geometry: {
        type: 'Point',
        coordinates: [lng, lat],
      },
      properties: {
        risk: 0,
      },
    })),
  };
}

/**
 * Produce a FeatureCollection for one hourly frame by reusing each feature's
 * geometry reference and swapping only the ``risk`` property.
 */
export function buildHeatmapFrameData(
  base: HeatmapFeatureCollection,
  frameValues: (RiskLevel | null)[] | undefined,
): HeatmapFeatureCollection {
  return {
    type: 'FeatureCollection',
    features: base.features.map((feature, index) => {
      const raw = frameValues?.[index];
      const risk = raw === null || raw === undefined ? -1 : raw;
      return {
        type: 'Feature',
        id: feature.id,
        geometry: feature.geometry,
        properties: { risk },
      };
    }),
  };
}

export function selectConditionFrames(
  heatmap: HeatmapResponse,
  condition: HeatmapCondition,
): (RiskLevel | null)[][] {
  if (condition === 'overall' || !heatmap.condition_frames) {
    return heatmap.frames;
  }
  return heatmap.condition_frames[condition] ?? heatmap.frames;
}

export interface FormattedHeatmapHour {
  dateTimeText: string;
  relativeText: string;
  ariaValueText: string;
}

export interface HeatmapHorizonState {
  rawMaxHour: number;
  sliderMaxHour: number;
  beyondHorizonFromHour: number | null;
  hasClampedHours: boolean;
  isCurrentBeyondHorizon: boolean;
  horizonNotice: string | null;
}

/**
 * Determine slider bounds and forecast-horizon warning state when departure
 * approaches the 15-day analysis limit and late heatmap hours exceed the
 * 16-day Open-Meteo horizon.
 */
export function getHeatmapHorizonState(
  heatmap: Pick<
    HeatmapResponse,
    'frames' | 'beyond_horizon_from_hour' | 'warnings'
  >,
  hourOffset = 0,
): HeatmapHorizonState {
  const rawMaxHour = Math.max(0, heatmap.frames.length - 1);
  const fromHour =
    typeof heatmap.beyond_horizon_from_hour === 'number'
      ? Math.max(0, Math.min(rawMaxHour + 1, heatmap.beyond_horizon_from_hour))
      : null;

  const warningFlagged = heatmap.warnings.some((w) =>
    w.toLowerCase().includes('forecast horizon'),
  );
  const hasClampedHours =
    (fromHour !== null && fromHour <= rawMaxHour) || warningFlagged;

  let sliderMaxHour = rawMaxHour;
  if (fromHour !== null && fromHour <= rawMaxHour) {
    sliderMaxHour = fromHour >= 1 ? fromHour - 1 : 0;
  }

  const isCurrentBeyondHorizon =
    (fromHour !== null && (fromHour === 0 || hourOffset >= fromHour)) ||
    (fromHour === null && warningFlagged && hourOffset > 0);

  let horizonNotice: string | null = null;
  if (fromHour !== null && fromHour <= rawMaxHour) {
    horizonNotice =
      fromHour >= 1
        ? `Slider limited to 0–${sliderMaxHour}h (16-day forecast horizon reached at Hour ${fromHour})`
        : 'All hours beyond 16-day forecast horizon (clamped to latest forecast)';
  } else if (warningFlagged) {
    horizonNotice = 'Late hours clamped to 16-day forecast horizon';
  }

  return {
    rawMaxHour,
    sliderMaxHour,
    beyondHorizonFromHour: fromHour,
    hasClampedHours,
    isCurrentBeyondHorizon,
    horizonNotice,
  };
}

/**
 * Format a heatmap hour offset relative to ``startTimeIso`` in the browser's
 * local timezone with timezone abbreviation and "Hour N of maxHour".
 */
export function formatHeatmapHourLabel(
  startTimeIso: string,
  hourOffset: number,
  maxHour = 48,
  timeZone?: string,
  beyondHorizon = false,
): FormattedHeatmapHour {
  const relativeText = `Hour ${hourOffset} of ${maxHour}`;
  const baseMs = Date.parse(startTimeIso);
  if (Number.isNaN(baseMs)) {
    const suffix = beyondHorizon ? ' · Beyond forecast horizon' : '';
    return {
      dateTimeText: `${startTimeIso}${suffix}`,
      relativeText,
      ariaValueText: `${relativeText}, ${startTimeIso}${suffix}`,
    };
  }

  const targetDate = new Date(baseMs + hourOffset * 3600_000);
  const formatted = new Intl.DateTimeFormat('en-US', {
    ...(timeZone ? { timeZone } : {}),
    month: 'short',
    day: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
    timeZoneName: 'short',
  }).format(targetDate);

  const dateTimeText = beyondHorizon
    ? `${formatted} (beyond forecast horizon)`
    : formatted;

  return {
    dateTimeText,
    relativeText,
    ariaValueText: `${relativeText}, ${dateTimeText}`,
  };
}
