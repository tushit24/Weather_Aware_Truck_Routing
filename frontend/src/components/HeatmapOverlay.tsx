import { memo, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { MapRef } from 'react-map-gl/mapbox';
import type {
  HeatmapCondition,
  HeatmapResponse,
  RiskLevel,
} from '../api/client';
import {
  buildBaseHeatmapCollection,
  buildHeatmapFrameData,
  formatHeatmapHourLabel,
  getHeatmapHorizonState,
  selectConditionFrames,
} from '../utils/heatmap';

const HEATMAP_SOURCE_ID = 'weather-heatmap-source';
const HEATMAP_LAYER_ID = 'weather-heatmap-layer';
const ANCHOR_LAYER_ID = 'routes-bottom-anchor';

const HEATMAP_RISK_COLORS: Record<RiskLevel, string> = {
  0: 'transparent',
  1: '#eab308',
  2: '#f97316',
  3: '#ef4444',
  4: '#3b0712',
};

const HEATMAP_RISK_LABELS: Record<RiskLevel, string> = {
  0: 'Low',
  1: 'Moderate',
  2: 'High',
  3: 'Severe',
  4: 'No Travel',
};

interface HeatmapOverlayProps {
  mapRef: React.RefObject<MapRef | null>;
  mapLoaded: boolean;
  heatmap: HeatmapResponse | null;
  isLoading: boolean;
  error: string | null;
  onRetry: () => void;
}

const CONDITION_OPTIONS: { value: HeatmapCondition; label: string }[] = [
  { value: 'overall', label: 'Overall' },
  { value: 'wind', label: 'Wind (load-adjusted)' },
  { value: 'rain', label: 'Rain' },
  { value: 'snow', label: 'Snow' },
];

export const HeatmapOverlay = memo(function HeatmapOverlay({
  mapRef,
  mapLoaded,
  heatmap,
  isLoading,
  error,
  onRetry,
}: HeatmapOverlayProps) {
  const [visible, setVisible] = useState(true);
  const [condition, setCondition] = useState<HeatmapCondition>('overall');
  const [isPlaying, setIsPlaying] = useState(false);
  const [mobileExpanded, setMobileExpanded] = useState(false);
  const [desktopExpanded, setDesktopExpanded] = useState(true);
  const [benchResult, setBenchResult] = useState<string | null>(null);

  // Refs for zero-re-render rAF scrubbing
  const currentHourRef = useRef(0);
  const visibleRef = useRef(visible);
  const rafIdRef = useRef<number | null>(null);
  const sliderRef = useRef<HTMLInputElement | null>(null);
  const forecastLabelRef = useRef<HTMLSpanElement | null>(null);
  const relativeLabelRef = useRef<HTMLSpanElement | null>(null);

  const horizonState = useMemo(
    () => (heatmap ? getHeatmapHorizonState(heatmap, 0) : null),
    [heatmap],
  );
  const maxHour = horizonState?.sliderMaxHour ?? 48;
  const hasConditionFrames = Boolean(heatmap?.condition_frames);
  const horizonNotice = horizonState?.horizonNotice ?? null;

  const baseCollection = useMemo(
    () => (heatmap ? buildBaseHeatmapCollection(heatmap.points) : null),
    [heatmap],
  );

  const activeFrames = useMemo(
    () => (heatmap ? selectConditionFrames(heatmap, condition) : []),
    [heatmap, condition],
  );

  const applyHourToMapAndLabels = useCallback(
    (hourIndex: number): number => {
      if (!heatmap || !baseCollection) return 0;
      const clamped = Math.max(0, Math.min(maxHour, hourIndex));
      currentHourRef.current = clamped;

      const stepHorizon = getHeatmapHorizonState(heatmap, clamped);
      const labels = formatHeatmapHourLabel(
        heatmap.start_time,
        clamped,
        maxHour,
        undefined,
        stepHorizon.isCurrentBeyondHorizon,
      );
      if (sliderRef.current) {
        sliderRef.current.value = String(clamped);
        sliderRef.current.setAttribute('aria-valuetext', labels.ariaValueText);
      }
      if (forecastLabelRef.current) {
        forecastLabelRef.current.textContent = `Forecast for ${labels.dateTimeText}`;
      }
      if (relativeLabelRef.current) {
        relativeLabelRef.current.textContent = labels.relativeText;
      }

      const map = mapRef.current?.getMap();
      const source = map?.getSource(HEATMAP_SOURCE_ID) as
        { setData: (data: unknown) => void } | undefined;
      if (source) {
        const frameData = buildHeatmapFrameData(
          baseCollection,
          activeFrames[clamped],
        );
        const t0 = performance.now();
        source.setData(frameData);
        return performance.now() - t0;
      }
      return 0;
    },
    [heatmap, baseCollection, activeFrames, maxHour, mapRef],
  );

  const scheduleHourUpdate = useCallback(
    (nextHour: number) => {
      const clamped = Math.max(0, Math.min(maxHour, nextHour));
      currentHourRef.current = clamped;

      if (rafIdRef.current !== null) {
        return;
      }
      rafIdRef.current = window.requestAnimationFrame(() => {
        rafIdRef.current = null;
        applyHourToMapAndLabels(currentHourRef.current);
      });
    },
    [applyHourToMapAndLabels, maxHour],
  );

  // Cancel pending rAF on unmount
  useEffect(() => {
    return () => {
      if (rafIdRef.current !== null) {
        window.cancelAnimationFrame(rafIdRef.current);
      }
    };
  }, []);

  // Reset hour & condition cleanly when a new heatmap dataset arrives
  useEffect(() => {
    currentHourRef.current = 0;
    setIsPlaying(false);
    setBenchResult(null);
    if (!heatmap?.condition_frames) {
      setCondition('overall');
    }
  }, [heatmap]);

  // Manage blurred circle heatmap source & layer below route lines and checkpoints.
  // We use a large circle layer with circle-blur (~0.9) colored directly by risk
  // level rather than Mapbox's native heatmap layer because native heatmaps add
  // overlapping density weights (causing clustered Moderate points to look hotter
  // than an isolated Severe point).
  useEffect(() => {
    if (!mapLoaded) return;
    const map = mapRef.current?.getMap();
    if (!map) return;

    if (!heatmap || !baseCollection || !heatmap.weather_available) {
      if (map.getLayer(HEATMAP_LAYER_ID)) {
        map.removeLayer(HEATMAP_LAYER_ID);
      }
      if (map.getSource(HEATMAP_SOURCE_ID)) {
        map.removeSource(HEATMAP_SOURCE_ID);
      }
      return;
    }

    const initialData = buildHeatmapFrameData(
      baseCollection,
      activeFrames[currentHourRef.current],
    );

    const existingSource = map.getSource(HEATMAP_SOURCE_ID) as
      { setData: (data: unknown) => void } | undefined;

    if (existingSource) {
      existingSource.setData(initialData);
    } else {
      map.addSource(HEATMAP_SOURCE_ID, {
        type: 'geojson',
        data: initialData as unknown as string,
      });
    }

    if (!map.getLayer(HEATMAP_LAYER_ID)) {
      const beforeId = map.getLayer(ANCHOR_LAYER_ID)
        ? ANCHOR_LAYER_ID
        : undefined;

      map.addLayer(
        {
          id: HEATMAP_LAYER_ID,
          type: 'circle',
          source: HEATMAP_SOURCE_ID,
          filter: ['>', ['get', 'risk'], 0],
          layout: {
            visibility: visibleRef.current ? 'visible' : 'none',
            'circle-sort-key': ['get', 'risk'],
          },
          paint: {
            // Scale radius by BOTH zoom (exponential base 2) and risk level so
            // Moderate points stay smaller and Severe/No Travel are prominent.
            'circle-radius': [
              'interpolate',
              ['exponential', 2],
              ['zoom'],
              3,
              [
                '*',
                24,
                [
                  'match',
                  ['get', 'risk'],
                  1,
                  0.72,
                  2,
                  0.92,
                  3,
                  1.18,
                  4,
                  1.38,
                  1,
                ],
              ],
              5,
              [
                '*',
                40,
                [
                  'match',
                  ['get', 'risk'],
                  1,
                  0.72,
                  2,
                  0.92,
                  3,
                  1.18,
                  4,
                  1.38,
                  1,
                ],
              ],
              8,
              [
                '*',
                68,
                [
                  'match',
                  ['get', 'risk'],
                  1,
                  0.72,
                  2,
                  0.92,
                  3,
                  1.18,
                  4,
                  1.38,
                  1,
                ],
              ],
              11,
              [
                '*',
                108,
                [
                  'match',
                  ['get', 'risk'],
                  1,
                  0.72,
                  2,
                  0.92,
                  3,
                  1.18,
                  4,
                  1.38,
                  1,
                ],
              ],
            ],
            // Moderate is soft & blurry; Severe and No Travel are sharper
            'circle-blur': [
              'match',
              ['get', 'risk'],
              1,
              0.85,
              2,
              0.65,
              3,
              0.42,
              4,
              0.28,
              0.7,
            ],
            'circle-color': [
              'match',
              ['get', 'risk'],
              1,
              HEATMAP_RISK_COLORS[1],
              2,
              HEATMAP_RISK_COLORS[2],
              3,
              HEATMAP_RISK_COLORS[3],
              4,
              HEATMAP_RISK_COLORS[4],
              'rgba(0,0,0,0)',
            ],
            // Distinct crisp ring on No Travel so it reads clearly on dark basemaps
            'circle-stroke-color': '#fecaca',
            'circle-stroke-width': ['case', ['==', ['get', 'risk'], 4], 2.2, 0],
            'circle-stroke-opacity': [
              'interpolate',
              ['linear'],
              ['zoom'],
              3,
              0.9,
              11,
              0.4,
              13,
              0.1,
            ],
            // Scale opacity by risk level and fade at high zoom
            'circle-opacity': [
              'interpolate',
              ['linear'],
              ['zoom'],
              3,
              [
                '*',
                0.9,
                [
                  'match',
                  ['get', 'risk'],
                  1,
                  0.4,
                  2,
                  0.62,
                  3,
                  0.86,
                  4,
                  0.95,
                  0,
                ],
              ],
              8,
              [
                '*',
                0.82,
                [
                  'match',
                  ['get', 'risk'],
                  1,
                  0.4,
                  2,
                  0.62,
                  3,
                  0.86,
                  4,
                  0.95,
                  0,
                ],
              ],
              11,
              [
                '*',
                0.38,
                [
                  'match',
                  ['get', 'risk'],
                  1,
                  0.4,
                  2,
                  0.62,
                  3,
                  0.86,
                  4,
                  0.95,
                  0,
                ],
              ],
              13,
              [
                '*',
                0.12,
                [
                  'match',
                  ['get', 'risk'],
                  1,
                  0.4,
                  2,
                  0.62,
                  3,
                  0.86,
                  4,
                  0.95,
                  0,
                ],
              ],
            ],
          },
        },
        beforeId,
      );
    }

    applyHourToMapAndLabels(currentHourRef.current);
  }, [
    mapLoaded,
    heatmap,
    baseCollection,
    activeFrames,
    mapRef,
    applyHourToMapAndLabels,
  ]);

  // Toggle visibility via layout property (never unmounts source/layer)
  useEffect(() => {
    visibleRef.current = visible;
    if (!mapLoaded) return;
    const map = mapRef.current?.getMap();
    if (!map || !map.getLayer(HEATMAP_LAYER_ID)) return;
    map.setLayoutProperty(
      HEATMAP_LAYER_ID,
      'visibility',
      visible ? 'visible' : 'none',
    );
  }, [mapLoaded, visible, mapRef]);

  // Play/pause advances 1 hour every ~500 ms and stops at end
  useEffect(() => {
    if (!isPlaying || !heatmap) return;
    const prefersReducedMotion =
      typeof window !== 'undefined' &&
      window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    if (prefersReducedMotion) {
      setIsPlaying(false);
      return;
    }

    const intervalId = window.setInterval(() => {
      if (currentHourRef.current >= maxHour) {
        setIsPlaying(false);
        return;
      }
      scheduleHourUpdate(currentHourRef.current + 1);
    }, 500);

    return () => window.clearInterval(intervalId);
  }, [isPlaying, heatmap, maxHour, scheduleHourUpdate]);

  const runDevBenchmark = useCallback(() => {
    if (!import.meta.env.DEV || !heatmap) return;
    const w = window as unknown as {
      __HEATMAP_PERF__?: { routeMapRenders: number };
    };
    const rendersBefore = w.__HEATMAP_PERF__?.routeMapRenders ?? 0;
    const resourcesBefore = performance.getEntriesByType('resource').length;
    const setDataTimes: number[] = [];
    const frameDeltas: number[] = [];
    let frameCount = 0;
    let lastTs = performance.now();
    const startTs = lastTs;

    setBenchResult('Running 5s scrub benchmark...');

    const step = (now: number) => {
      frameDeltas.push(now - lastTs);
      lastTs = now;

      const hour = frameCount % (maxHour + 1);
      setDataTimes.push(applyHourToMapAndLabels(hour));
      frameCount += 1;

      if (now - startTs < 5000 || frameCount < 120) {
        window.requestAnimationFrame(step);
        return;
      }

      const rendersAfter = w.__HEATMAP_PERF__?.routeMapRenders ?? 0;
      const resourcesAfter = performance.getEntriesByType('resource').length;
      const sorted = [...setDataTimes].sort((a, b) => a - b);
      const avgSetData =
        setDataTimes.reduce((acc, v) => acc + v, 0) / setDataTimes.length;
      const p95SetData =
        sorted[Math.min(sorted.length - 1, Math.floor(sorted.length * 0.95))];
      const totalSec = (now - startTs) / 1000;
      const fps = frameCount / totalSec;
      const dropped = frameDeltas.slice(1).filter((d) => d > 32).length;

      setBenchResult(
        `frames=${frameCount}, setDataAvg=${avgSetData.toFixed(3)}ms, setDataP95=${p95SetData.toFixed(3)}ms, routeMapRenders=${rendersAfter - rendersBefore}, fps=${fps.toFixed(1)}, dropped(>32ms)=${dropped}, networkReqs=${resourcesAfter - resourcesBefore}`,
      );
      applyHourToMapAndLabels(0);
    };

    window.requestAnimationFrame(step);
  }, [heatmap, maxHour, applyHourToMapAndLabels]);

  if (!isLoading && !error && !heatmap) {
    return null;
  }

  const initialLabels = heatmap
    ? formatHeatmapHourLabel(
        heatmap.start_time,
        0,
        maxHour,
        undefined,
        horizonState?.isCurrentBeyondHorizon ?? false,
      )
    : null;

  return (
    <div className="pointer-events-none absolute inset-x-2 bottom-2 z-10 flex flex-col items-start gap-2 sm:bottom-auto sm:left-auto sm:right-14 sm:top-2.5 sm:items-end">
      {isLoading ? (
        <div className="pointer-events-auto inline-flex items-center gap-2 rounded-lg border border-slate-700 bg-slate-950/85 px-3 py-1.5 text-xs text-slate-200 shadow-lg backdrop-blur">
          <span className="h-2 w-2 motion-safe:animate-pulse rounded-full bg-sky-400" />
          Loading 0–48h weather heatmap...
        </div>
      ) : null}

      {error ? (
        <div className="pointer-events-auto flex items-center gap-3 rounded-lg border border-amber-500/40 bg-amber-950/85 px-3 py-2 text-xs text-amber-200 shadow-lg backdrop-blur">
          <span>Heatmap unavailable: {error}</span>
          <button
            type="button"
            onClick={onRetry}
            className="rounded bg-amber-500/20 px-2 py-0.5 font-semibold text-amber-100 hover:bg-amber-500/30"
          >
            Retry
          </button>
        </div>
      ) : null}

      {heatmap ? (
        <div className="pointer-events-auto w-full max-w-lg rounded-xl border border-slate-700/75 bg-slate-950/75 px-2.5 py-2 text-xs text-slate-200 shadow-xl backdrop-blur-md">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex w-full items-center justify-between gap-2">
              <div className="min-w-0">
                <span
                  ref={relativeLabelRef}
                  className="font-semibold text-sky-300"
                >
                  {initialLabels?.relativeText}
                </span>
                <span
                  ref={forecastLabelRef}
                  className="ml-2 font-semibold text-white"
                >
                  Forecast for {initialLabels?.dateTimeText}
                </span>
              </div>

              <div className="flex shrink-0 items-center gap-1.5">
                <button
                  type="button"
                  aria-expanded={mobileExpanded}
                  onClick={() => setMobileExpanded((prev) => !prev)}
                  className="rounded-lg border border-slate-700 bg-slate-900/90 px-2 py-0.5 text-[11px] font-medium text-sky-300 hover:bg-slate-800 sm:hidden"
                >
                  {mobileExpanded ? 'Collapse ▴' : 'Heatmap ▾'}
                </button>
                <button
                  type="button"
                  aria-expanded={desktopExpanded}
                  aria-label={
                    desktopExpanded
                      ? 'Collapse heatmap controls'
                      : 'Expand heatmap controls'
                  }
                  onClick={() => setDesktopExpanded((prev) => !prev)}
                  className="hidden rounded-lg border border-slate-700 bg-slate-900/90 px-2 py-0.5 text-[11px] font-medium text-sky-300 hover:bg-slate-800 sm:inline-flex"
                >
                  {desktopExpanded ? 'Hide Bar ▴' : 'Heatmap ▾'}
                </button>
              </div>
            </div>

            <div
              className={`${mobileExpanded ? 'flex' : 'hidden'} ${desktopExpanded ? 'sm:flex' : 'sm:hidden'} flex-wrap items-center gap-2`}
            >
              {hasConditionFrames ? (
                <div
                  role="group"
                  aria-label="Heatmap weather condition"
                  className="inline-flex overflow-hidden rounded-lg border border-slate-700 bg-slate-900"
                >
                  {CONDITION_OPTIONS.map((opt) => (
                    <button
                      key={opt.value}
                      type="button"
                      onClick={() => setCondition(opt.value)}
                      className={`px-2 py-1 text-[11px] font-medium transition ${
                        condition === opt.value
                          ? 'bg-sky-500 text-slate-950'
                          : 'text-slate-300 hover:bg-slate-800'
                      }`}
                    >
                      {opt.label}
                    </button>
                  ))}
                </div>
              ) : null}

              <button
                type="button"
                onClick={() => setVisible((prev) => !prev)}
                className="rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1 text-[11px] font-medium text-slate-200 hover:bg-slate-800"
              >
                {visible ? 'Hide Heatmap' : 'Show Heatmap'}
              </button>

              {import.meta.env.DEV && heatmap.weather_available ? (
                <button
                  type="button"
                  onClick={runDevBenchmark}
                  className="rounded-lg border border-slate-700 bg-slate-900 px-2 py-1 text-[11px] font-medium text-sky-300 hover:bg-slate-800"
                >
                  Profile 120f
                </button>
              ) : null}
            </div>
          </div>

          {heatmap.weather_available ? (
            <div
              className={`${mobileExpanded ? 'flex' : 'hidden'} ${desktopExpanded ? 'sm:flex' : 'sm:hidden'} mt-2 items-center gap-2.5`}
            >
              <button
                type="button"
                aria-label={
                  isPlaying
                    ? 'Pause forecast playback'
                    : 'Play forecast playback'
                }
                onClick={() => {
                  const prefersReduced =
                    typeof window !== 'undefined' &&
                    window.matchMedia('(prefers-reduced-motion: reduce)')
                      .matches;
                  if (prefersReduced) return;
                  if (!isPlaying && currentHourRef.current >= maxHour) {
                    scheduleHourUpdate(0);
                  }
                  setIsPlaying((prev) => !prev);
                }}
                className="shrink-0 rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1 text-[11px] font-semibold text-white hover:bg-slate-800"
              >
                {isPlaying ? 'Pause' : 'Play'}
              </button>

              <input
                ref={sliderRef}
                type="range"
                min={0}
                max={maxHour}
                step={1}
                defaultValue={0}
                aria-label="Forecast hour"
                aria-valuetext={initialLabels?.ariaValueText}
                onPointerDown={() => {
                  if (isPlaying) setIsPlaying(false);
                }}
                onMouseDown={() => {
                  if (isPlaying) setIsPlaying(false);
                }}
                onTouchStart={() => {
                  if (isPlaying) setIsPlaying(false);
                }}
                onInput={(e) => {
                  const val = Number((e.target as HTMLInputElement).value);
                  scheduleHourUpdate(val);
                }}
                onChange={(e) => {
                  const val = Number(e.target.value);
                  scheduleHourUpdate(val);
                }}
                onKeyDown={(e) => {
                  let next: number | null = null;
                  if (e.key === 'ArrowRight' || e.key === 'ArrowUp') {
                    next = currentHourRef.current + 1;
                  } else if (e.key === 'ArrowLeft' || e.key === 'ArrowDown') {
                    next = currentHourRef.current - 1;
                  } else if (e.key === 'PageUp') {
                    next = currentHourRef.current + 6;
                  } else if (e.key === 'PageDown') {
                    next = currentHourRef.current - 6;
                  } else if (e.key === 'Home') {
                    next = 0;
                  } else if (e.key === 'End') {
                    next = maxHour;
                  }
                  if (next !== null) {
                    e.preventDefault();
                    if (isPlaying) setIsPlaying(false);
                    scheduleHourUpdate(next);
                  }
                }}
                className="h-7 w-full cursor-pointer touch-pan-x accent-sky-400 sm:h-5"
              />

              <span className="shrink-0 text-[11px] text-slate-400">
                0–{maxHour}h
              </span>
            </div>
          ) : (
            <p className="mt-2 text-[11px] text-amber-300">
              Heatmap weather data unavailable for this corridor.
            </p>
          )}

          {/* Heatmap Legend + Horizon / Warnings */}
          <div
            className={`${mobileExpanded ? 'flex' : 'hidden'} ${desktopExpanded ? 'sm:flex' : 'sm:hidden'} mt-1.5 flex-wrap items-center justify-between gap-2 border-t border-slate-800/80 pt-1.5 text-[10px] text-slate-300`}
          >
            <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1">
              <span className="font-semibold uppercase tracking-wider text-slate-400">
                Heatmap:
              </span>
              {([0, 1, 2, 3, 4] as RiskLevel[]).map((lvl) => (
                <span key={lvl} className="inline-flex items-center gap-1">
                  <span
                    className={`inline-block h-2.5 w-2.5 rounded-full border ${
                      lvl === 4 ? 'border-rose-200' : 'border-white/60'
                    }`}
                    style={{
                      backgroundColor:
                        lvl === 0 ? 'transparent' : HEATMAP_RISK_COLORS[lvl],
                    }}
                  />
                  <span>{HEATMAP_RISK_LABELS[lvl]}</span>
                </span>
              ))}
            </div>

            {horizonNotice ? (
              <span className="text-amber-300">{horizonNotice}</span>
            ) : null}
          </div>

          {import.meta.env.DEV && benchResult ? (
            <p
              data-testid="bench-output"
              className="mt-1.5 rounded bg-slate-900 px-2 py-1 font-mono text-[10px] text-emerald-300"
            >
              {benchResult}
            </p>
          ) : null}

          {heatmap.warnings.length > 0 ? (
            <div
              className={`${mobileExpanded ? 'block' : 'hidden'} ${desktopExpanded ? 'sm:block' : 'sm:hidden'} mt-1.5 space-y-0.5 text-[11px] text-amber-200`}
            >
              {heatmap.warnings.map((w) => (
                <p key={w}>• {w}</p>
              ))}
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  );
});
