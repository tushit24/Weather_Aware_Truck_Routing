import { memo, useEffect, useMemo, useRef, useState } from 'react';
import Map, {
  Layer,
  NavigationControl,
  Popup,
  Source,
  type MapMouseEvent,
  type MapRef,
} from 'react-map-gl/mapbox';
import 'mapbox-gl/dist/mapbox-gl.css';
import type { AnalyzeResponse, AnalyzeRoute, RiskLevel } from '../api/client';
import {
  formatRouteDisplayName,
  getRouteColor,
  RISK_VISUALS,
} from '../utils/risk';
import { formatCheckpointEtaLocal } from '../utils/timezone';

const MAPBOX_TOKEN = import.meta.env.VITE_MAPBOX_TOKEN || '';

const EMPTY_ANCHOR_GEOJSON = {
  type: 'FeatureCollection' as const,
  features: [],
};

interface RouteMapProps {
  mapRef: React.RefObject<MapRef | null>;
  onMapLoad: () => void;
  mapLoaded: boolean;
  analysis: AnalyzeResponse | null;
  selectedRouteId: string | null;
  onSelectRoute: (routeId: string) => void;
}

interface ActivePopupState {
  lat: number;
  lng: number;
  anchor: 'top' | 'bottom';
  mile: number;
  eta: string;
  wind_mph: number | null;
  rain_in_hr: number | null;
  snow_in_hr: number | null;
  risk_level: RiskLevel | null;
  risk_label: string | null;
  reasons: string[];
}

const US_INITIAL_VIEW = {
  longitude: -96.5,
  latitude: 39.5,
  zoom: 3.7,
};

function computeRoutesBounds(
  routes: AnalyzeRoute[],
): [[number, number], [number, number]] | null {
  let minLng = Infinity;
  let minLat = Infinity;
  let maxLng = -Infinity;
  let maxLat = -Infinity;

  for (const route of routes) {
    for (const [lng, lat] of route.geometry) {
      if (lng < minLng) minLng = lng;
      if (lat < minLat) minLat = lat;
      if (lng > maxLng) maxLng = lng;
      if (lat > maxLat) maxLat = lat;
    }
  }

  if (!Number.isFinite(minLng)) {
    return null;
  }
  return [
    [minLng, minLat],
    [maxLng, maxLat],
  ];
}

export const RouteMap = memo(function RouteMap({
  mapRef,
  onMapLoad,
  mapLoaded,
  analysis,
  selectedRouteId,
  onSelectRoute,
}: RouteMapProps) {
  if (import.meta.env.DEV) {
    const w = window as unknown as {
      __HEATMAP_PERF__?: { routeMapRenders: number; setDataTimesMs: number[] };
    };
    w.__HEATMAP_PERF__ ??= { routeMapRenders: 0, setDataTimesMs: [] };
    w.__HEATMAP_PERF__.routeMapRenders =
      (w.__HEATMAP_PERF__.routeMapRenders ?? 0) + 1;
  }

  const lastFitKeyRef = useRef<string | null>(null);
  const [cursor, setCursor] = useState<string>('grab');
  const [activePopup, setActivePopup] = useState<ActivePopupState | null>(null);
  const [mobileLegendOpen, setMobileLegendOpen] = useState(false);

  const routes = useMemo(() => analysis?.routes ?? [], [analysis?.routes]);
  const recommendedId = analysis?.recommended_route_id ?? null;

  // Stable route GeoJSON sources memoized ONLY on routes (never on selectedRouteId)
  const routeSources = useMemo(
    () =>
      routes.map((route, idx) => ({
        route,
        color: getRouteColor(idx),
        data: {
          type: 'Feature' as const,
          properties: {
            routeId: route.id,
          },
          geometry: {
            type: 'LineString' as const,
            coordinates: route.geometry,
          },
        },
      })),
    [routes],
  );

  // Single shared checkpoints GeoJSON source memoized ONLY on routes
  const checkpointsGeoJson = useMemo(
    () => ({
      type: 'FeatureCollection' as const,
      features: routes.flatMap((route) =>
        route.checkpoints.map((cp, idx) => ({
          type: 'Feature' as const,
          id: `${route.id}-${idx}`,
          geometry: {
            type: 'Point' as const,
            coordinates: [cp.lng, cp.lat],
          },
          properties: {
            routeId: route.id,
            mile: cp.mile,
            eta: cp.eta,
            lat: cp.lat,
            lng: cp.lng,
            wind_mph: cp.weather?.wind_mph ?? null,
            rain_in_hr: cp.weather?.rain_in_hr ?? null,
            snow_in_hr: cp.weather?.snow_in_hr ?? null,
            risk_level: cp.risk_level,
            risk_label: cp.risk_label ?? 'Unavailable',
            reasonsJson: JSON.stringify(cp.reasons ?? []),
          },
        })),
      ),
    }),
    [routes],
  );

  const interactiveLayerIds = useMemo(
    () => ['checkpoints-circle', ...routes.map((r) => `route-line-${r.id}`)],
    [routes],
  );

  // Clear popup if user switches to a different route
  useEffect(() => {
    setActivePopup(null);
  }, [selectedRouteId, analysis]);

  // Move selected route line layer to draw on top of unselected lines (below checkpoints)
  useEffect(() => {
    if (!mapLoaded || !selectedRouteId) return;
    const map = mapRef.current?.getMap();
    if (!map) return;

    const selectedLayerId = `route-line-${selectedRouteId}`;
    if (map.getLayer(selectedLayerId) && map.getLayer('checkpoints-circle')) {
      map.moveLayer(selectedLayerId, 'checkpoints-circle');
    }
  }, [mapLoaded, selectedRouteId, routes, mapRef]);

  // Fit map bounds once per new analysis result (do not refit when switching routes)
  const analysisFitKey = useMemo(
    () =>
      routes
        .map((r) => `${r.id}:${r.distance_miles}:${r.geometry.length}`)
        .join('|'),
    [routes],
  );

  useEffect(() => {
    if (!mapLoaded || routes.length === 0 || !analysisFitKey) return;
    if (lastFitKeyRef.current === analysisFitKey) return;

    const bounds = computeRoutesBounds(routes);
    if (!bounds) return;

    lastFitKeyRef.current = analysisFitKey;
    const isDesktop =
      typeof window !== 'undefined' && window.innerWidth >= 1024;
    const prefersReducedMotion =
      typeof window !== 'undefined' &&
      window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    mapRef.current?.fitBounds(bounds, {
      padding: isDesktop
        ? { top: 120, bottom: 112, left: 56, right: 56 }
        : { top: 52, bottom: 68, left: 24, right: 24 },
      duration: prefersReducedMotion ? 0 : 650,
    });
  }, [mapLoaded, analysisFitKey, routes, mapRef]);

  function handleMapClick(e: MapMouseEvent) {
    const features = (e.features ?? []) as unknown as Array<{
      layer?: { id?: string };
      properties?: Record<string, unknown> | null;
    }>;
    if (features.length === 0) {
      setActivePopup(null);
      return;
    }

    const cpFeature = features.find(
      (f) => f.layer?.id === 'checkpoints-circle',
    );
    if (cpFeature && cpFeature.properties) {
      const p = cpFeature.properties;
      let parsedReasons: string[];
      try {
        parsedReasons = JSON.parse(String(p.reasonsJson || '[]')) as string[];
      } catch {
        parsedReasons = [];
      }

      const rawRisk = p.risk_level;
      const riskLevel =
        rawRisk === null || rawRisk === undefined || rawRisk === 'null'
          ? null
          : (Number(rawRisk) as RiskLevel);

      const canvasHeight = mapRef.current?.getCanvas().clientHeight ?? 600;
      const popupAnchor: 'top' | 'bottom' =
        e.point.y < canvasHeight * 0.55 ? 'top' : 'bottom';

      setActivePopup({
        lat: Number(p.lat),
        lng: Number(p.lng),
        anchor: popupAnchor,
        mile: Number(p.mile),
        eta: String(p.eta),
        wind_mph:
          p.wind_mph === null ||
          p.wind_mph === undefined ||
          p.wind_mph === 'null'
            ? null
            : Number(p.wind_mph),
        rain_in_hr:
          p.rain_in_hr === null ||
          p.rain_in_hr === undefined ||
          p.rain_in_hr === 'null'
            ? null
            : Number(p.rain_in_hr),
        snow_in_hr:
          p.snow_in_hr === null ||
          p.snow_in_hr === undefined ||
          p.snow_in_hr === 'null'
            ? null
            : Number(p.snow_in_hr),
        risk_level: riskLevel,
        risk_label: p.risk_label ? String(p.risk_label) : null,
        reasons: parsedReasons,
      });
      return;
    }

    const routeFeature = features.find((f) =>
      f.layer?.id?.startsWith('route-line-'),
    );
    if (routeFeature?.properties?.routeId) {
      onSelectRoute(String(routeFeature.properties.routeId));
      setActivePopup(null);
    }
  }

  if (!MAPBOX_TOKEN) {
    return (
      <div className="flex h-full w-full items-center justify-center bg-slate-950 p-6">
        <div className="max-w-md rounded-xl border border-rose-500/40 bg-rose-950/40 p-5 text-center text-sm text-rose-200">
          Missing <code className="font-mono">VITE_MAPBOX_TOKEN</code> in
          environment variables.
        </div>
      </div>
    );
  }

  return (
    <div className="relative h-full min-h-[420px] w-full flex-1 bg-slate-950">
      <div className="absolute inset-0">
        <Map
          ref={mapRef}
          mapboxAccessToken={MAPBOX_TOKEN}
          initialViewState={US_INITIAL_VIEW}
          mapStyle="mapbox://styles/mapbox/dark-v11"
          style={{ width: '100%', height: '100%' }}
          cursor={cursor}
          interactiveLayerIds={interactiveLayerIds}
          onLoad={onMapLoad}
          onMouseEnter={() => setCursor('pointer')}
          onMouseLeave={() => setCursor('grab')}
          onClick={handleMapClick}
        >
          <NavigationControl position="top-right" />

          {/* Invisible anchor layer ensuring heatmap always inserts below routes & checkpoints */}
          <Source
            id="heatmap-anchor-src"
            type="geojson"
            data={EMPTY_ANCHOR_GEOJSON}
          >
            <Layer
              id="routes-bottom-anchor"
              type="circle"
              paint={{ 'circle-radius': 0, 'circle-opacity': 0 }}
            />
          </Source>

          {routeSources.map(({ route, color, data }) => {
            const isSelected = route.id === selectedRouteId;
            const isRecommended = route.id === recommendedId;
            return (
              <Source
                key={route.id}
                id={`route-source-${route.id}`}
                type="geojson"
                data={data}
              >
                <Layer
                  id={`route-line-${route.id}`}
                  type="line"
                  layout={{
                    'line-cap': 'round',
                    'line-join': 'round',
                  }}
                  paint={{
                    'line-color': color,
                    'line-width': isSelected
                      ? isRecommended
                        ? 7.5
                        : 6.5
                      : isRecommended
                        ? 4.5
                        : 3.2,
                    'line-opacity': isSelected ? 0.96 : 0.42,
                  }}
                />
              </Source>
            );
          })}

          <Source
            id="checkpoints-source"
            type="geojson"
            data={checkpointsGeoJson}
          >
            <Layer
              id="checkpoints-circle"
              type="circle"
              filter={['==', ['get', 'routeId'], selectedRouteId ?? '']}
              paint={{
                'circle-color': [
                  'match',
                  ['get', 'risk_level'],
                  0,
                  RISK_VISUALS[0].hex,
                  1,
                  RISK_VISUALS[1].hex,
                  2,
                  RISK_VISUALS[2].hex,
                  3,
                  RISK_VISUALS[3].hex,
                  4,
                  RISK_VISUALS[4].hex,
                  '#64748b',
                ],
                'circle-stroke-color': '#ffffff',
                'circle-stroke-width': [
                  'case',
                  ['==', ['get', 'risk_level'], 4],
                  2.5,
                  1.5,
                ],
                'circle-radius': [
                  'case',
                  ['>=', ['coalesce', ['get', 'risk_level'], 0], 3],
                  7.5,
                  6,
                ],
              }}
            />
          </Source>

          {activePopup ? (
            <Popup
              longitude={activePopup.lng}
              latitude={activePopup.lat}
              anchor={activePopup.anchor}
              className="z-40"
              closeOnClick={false}
              onClose={() => setActivePopup(null)}
              maxWidth="min(300px, calc(100vw - 2rem))"
            >
              <div className="space-y-1.5 text-xs text-slate-900">
                <div className="flex items-center justify-between gap-2 border-b border-slate-200 pb-1">
                  <span className="font-bold">
                    Mile {activePopup.mile.toFixed(1)}
                  </span>
                  <span className="inline-flex items-center gap-1.5 rounded border border-slate-300 bg-slate-100 px-1.5 py-0.5 text-[11px] font-semibold">
                    <span
                      className="inline-block h-2.5 w-2.5 rounded-full border border-slate-400"
                      style={{
                        backgroundColor:
                          activePopup.risk_level !== null
                            ? RISK_VISUALS[activePopup.risk_level].hex
                            : '#64748b',
                      }}
                    />
                    {activePopup.risk_label ?? 'Unavailable'}
                  </span>
                </div>

                <div>
                  <span className="font-semibold">ETA (local):</span>{' '}
                  {formatCheckpointEtaLocal(
                    activePopup.eta,
                    activePopup.lat,
                    activePopup.lng,
                  )}
                </div>

                {activePopup.wind_mph !== null ? (
                  <div className="grid grid-cols-3 gap-1 rounded bg-slate-100 p-1.5 text-center">
                    <div>
                      <div className="text-[10px] text-slate-500">Wind</div>
                      <div className="font-semibold">
                        {activePopup.wind_mph.toFixed(1)} mph
                      </div>
                    </div>
                    <div>
                      <div className="text-[10px] text-slate-500">Rain</div>
                      <div className="font-semibold">
                        {(activePopup.rain_in_hr ?? 0).toFixed(2)} in/hr
                      </div>
                    </div>
                    <div>
                      <div className="text-[10px] text-slate-500">Snow</div>
                      <div className="font-semibold">
                        {(activePopup.snow_in_hr ?? 0).toFixed(2)} in/hr
                      </div>
                    </div>
                  </div>
                ) : (
                  <p className="text-slate-600">
                    Weather forecast unavailable.
                  </p>
                )}

                {activePopup.reasons.length > 0 ? (
                  <div className="space-y-0.5 border-t border-slate-200 pt-1 text-[11px] text-slate-800">
                    {activePopup.reasons.map((reason) => (
                      <p
                        key={reason}
                        className={
                          reason.toLowerCase().includes('escalated')
                            ? 'font-semibold text-rose-700'
                            : ''
                        }
                      >
                        • {reason}
                      </p>
                    ))}
                  </div>
                ) : null}
              </div>
            </Popup>
          ) : null}
        </Map>
      </div>

      {/* Legend: compact toggle chip at top-left on mobile, full panel at bottom-left on >= sm */}
      <div className="pointer-events-auto absolute top-2 left-2 z-10 max-w-[calc(100%-3.75rem)] rounded-lg border border-slate-700/80 bg-slate-950/90 px-2.5 py-1 text-[10px] text-slate-200 shadow-lg backdrop-blur sm:top-auto sm:bottom-3 sm:left-3 sm:max-w-[calc(100%-1.5rem)] sm:px-3 sm:py-2 sm:text-[11px]">
        <button
          type="button"
          aria-expanded={mobileLegendOpen}
          onClick={() => setMobileLegendOpen((prev) => !prev)}
          className="flex items-center gap-1.5 font-semibold text-slate-200 sm:hidden"
        >
          <span>Legend</span>
          <span aria-hidden="true">{mobileLegendOpen ? '▴' : '▾'}</span>
        </button>

        <div className={mobileLegendOpen ? 'mt-1.5 block' : 'hidden sm:block'}>
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <span className="font-semibold uppercase tracking-wider text-slate-400 text-[10px]">
              Checkpoints:
            </span>
            {([0, 1, 2, 3, 4] as RiskLevel[]).map((lvl) => {
              const v = RISK_VISUALS[lvl];
              return (
                <span key={lvl} className="inline-flex items-center gap-1.5">
                  <span
                    className="inline-block h-2.5 w-2.5 rounded-full border border-white/80"
                    style={{ backgroundColor: v.hex }}
                  />
                  <span>{v.label}</span>
                </span>
              );
            })}
          </div>

          {routes.length > 0 ? (
            <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 border-t border-slate-800 pt-1.5">
              <span className="font-semibold uppercase tracking-wider text-slate-400 text-[10px]">
                Routes:
              </span>
              {routes.map((r, idx) => (
                <button
                  key={r.id}
                  type="button"
                  onClick={() => onSelectRoute(r.id)}
                  className={`inline-flex items-center gap-1.5 rounded px-1 py-0.5 transition ${
                    r.id === selectedRouteId
                      ? 'bg-slate-800 font-semibold text-white'
                      : 'text-slate-300 hover:text-white'
                  }`}
                >
                  <span
                    className="inline-block w-4 rounded"
                    style={{
                      backgroundColor: getRouteColor(idx),
                      height: r.id === recommendedId ? '4px' : '2.5px',
                    }}
                  />
                  <span>
                    {formatRouteDisplayName(r.id, idx)}
                    {r.id === recommendedId ? ' (Recommended)' : ''}
                  </span>
                </button>
              ))}
            </div>
          ) : null}
        </div>
      </div>
    </div>
  );
});
