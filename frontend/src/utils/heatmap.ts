import type { HeatmapCondition, HeatmapResponse, RiskLevel } from '../api/client';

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

/**
 * Format a heatmap hour offset relative to ``startTimeIso`` in the browser's
 * local timezone with timezone abbreviation and "+N h from departure".
 */
export function formatHeatmapHourLabel(
  startTimeIso: string,
  hourOffset: number,
  timeZone?: string,
): FormattedHeatmapHour {
  const baseMs = Date.parse(startTimeIso);
  if (Number.isNaN(baseMs)) {
    const relativeText = `+${hourOffset} h from departure`;
    return {
      dateTimeText: startTimeIso,
      relativeText,
      ariaValueText: `${startTimeIso}, ${relativeText}`,
    };
  }

  const targetDate = new Date(baseMs + hourOffset * 3600_000);
  const dateTimeText = new Intl.DateTimeFormat('en-US', {
    ...(timeZone ? { timeZone } : {}),
    month: 'short',
    day: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
    timeZoneName: 'short',
  }).format(targetDate);
  const relativeText = `+${hourOffset} h from departure`;

  return {
    dateTimeText,
    relativeText,
    ariaValueText: `${dateTimeText}, ${relativeText}`,
  };
}
