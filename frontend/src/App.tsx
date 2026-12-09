import {
  lazy,
  Suspense,
  useCallback,
  useEffect,
  useRef,
  useState,
} from 'react';
import { useMutation } from '@tanstack/react-query';
import type { MapRef } from 'react-map-gl/mapbox';
import {
  analyzeTrip,
  ApiClientError,
  fetchGeocode,
  fetchHeatmap,
  warmUpHealth,
  type AnalyzeResponse,
  type HeatmapResponse,
  type Place,
} from './api/client';
import { RouteCard } from './components/RouteCard';
import { TripForm, type TripFormValues } from './components/TripForm';
import { formatIsoForDisplay } from './utils/datetime';
import {
  hydrateAnalysisFromOpenMeteo,
  hydrateHeatmapFromOpenMeteo,
} from './utils/weatherFallback';

const RouteMap = lazy(() =>
  import('./components/RouteMap').then((mod) => ({ default: mod.RouteMap })),
);
const HeatmapOverlay = lazy(() =>
  import('./components/HeatmapOverlay').then((mod) => ({
    default: mod.HeatmapOverlay,
  })),
);

interface HeatmapParamsSnapshot {
  routeSetId: string | null;
  origin: Place;
  destination: Place;
  departure: string;
  loadLb: number;
}

export function App() {
  const mapRef = useRef<MapRef | null>(null);
  const [mapLoaded, setMapLoaded] = useState(false);

  const activeAnalyzeControllerRef = useRef<AbortController | null>(null);
  const activeHeatmapControllerRef = useRef<AbortController | null>(null);
  const lastHeatmapKeyRef = useRef<string | null>(null);

  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [submittedDepartureIso, setSubmittedDepartureIso] = useState<
    string | null
  >(null);
  const [analysisResult, setAnalysisResult] = useState<AnalyzeResponse | null>(
    null,
  );
  const [selectedRouteId, setSelectedRouteId] = useState<string | null>(null);

  const [heatmapParams, setHeatmapParams] =
    useState<HeatmapParamsSnapshot | null>(null);
  const [heatmapResult, setHeatmapResult] = useState<HeatmapResponse | null>(
    null,
  );
  const [heatmapLoading, setHeatmapLoading] = useState(false);
  const [heatmapError, setHeatmapError] = useState<string | null>(null);
  const [backendWaking, setBackendWaking] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    let settled = false;
    const wakeNoticeTimer = window.setTimeout(() => {
      if (!settled && !controller.signal.aborted) {
        setBackendWaking(true);
      }
    }, 3000);

    void warmUpHealth(controller.signal).then(() => {
      settled = true;
      window.clearTimeout(wakeNoticeTimer);
      if (!controller.signal.aborted) {
        setBackendWaking(false);
      }
    });

    return () => {
      settled = true;
      window.clearTimeout(wakeNoticeTimer);
      controller.abort();
    };
  }, []);

  // Dev-only ?demo=1 loader; completely stripped from production builds
  useEffect(() => {
    if (!import.meta.env.DEV) {
      return;
    }
    const params = new URLSearchParams(window.location.search);
    if (params.get('demo') === '1') {
      void import('./dev/demoAnalysis').then(
        ({ DEMO_ANALYSIS, DEMO_HEATMAP }) => {
          setAnalysisResult(DEMO_ANALYSIS);
          setSelectedRouteId(DEMO_ANALYSIS.recommended_route_id);
          setHeatmapResult(DEMO_HEATMAP);
        },
      );
    }
  }, []);

  const triggerHeatmapFetch = useCallback((snapshot: HeatmapParamsSnapshot) => {
    activeHeatmapControllerRef.current?.abort();
    const controller = new AbortController();
    activeHeatmapControllerRef.current = controller;

    setHeatmapLoading(true);
    setHeatmapError(null);

    void fetchHeatmap(
      {
        route_set_id: snapshot.routeSetId,
        origin: snapshot.origin,
        destination: snapshot.destination,
        departure: snapshot.departure,
        load_lb: snapshot.loadLb,
      },
      controller.signal,
    )
      .then(async (data) => {
        if (controller.signal.aborted) return;
        const hasMissing =
          !data.weather_available ||
          data.frames.some((row) => row.some((cell) => cell === null));
        if (hasMissing && data.points.length > 0) {
          try {
            data = await hydrateHeatmapFromOpenMeteo(
              data,
              snapshot.loadLb,
              controller.signal,
            );
          } catch {
            // Keep partial/unavailable backend response if browser fetch fails
          }
        }
        if (controller.signal.aborted) return;
        setHeatmapResult(data);
        setHeatmapLoading(false);
      })
      .catch((err) => {
        if ((err as Error).name === 'AbortError' || controller.signal.aborted) {
          return;
        }
        setHeatmapLoading(false);
        setHeatmapError(
          err instanceof ApiClientError
            ? err.message
            : (err as Error).message || 'Failed to load weather heatmap.',
        );
      });
  }, []);

  // Cleanup in-flight heatmap fetch on unmount
  useEffect(() => {
    return () => {
      activeHeatmapControllerRef.current?.abort();
    };
  }, []);

  const analyzeMutation = useMutation({
    mutationFn: async (values: TripFormValues) => {
      activeAnalyzeControllerRef.current?.abort();
      activeHeatmapControllerRef.current?.abort();
      const controller = new AbortController();
      activeAnalyzeControllerRef.current = controller;

      let originPlace: Place | null = values.originPlace;
      if (!originPlace) {
        const matches = await fetchGeocode(
          values.originText,
          controller.signal,
        );
        if (matches.length === 0) {
          throw new ApiClientError(
            `No US location matched origin "${values.originText}".`,
            'origin_not_found',
            404,
          );
        }
        originPlace = matches[0];
      }

      let destinationPlace: Place | null = values.destinationPlace;
      if (!destinationPlace) {
        const matches = await fetchGeocode(
          values.destinationText,
          controller.signal,
        );
        if (matches.length === 0) {
          throw new ApiClientError(
            `No US location matched destination "${values.destinationText}".`,
            'destination_not_found',
            404,
          );
        }
        destinationPlace = matches[0];
      }

      let data = await analyzeTrip(
        {
          origin: originPlace,
          destination: destinationPlace,
          departure: values.departureIso,
          load_lb: values.loadLb,
          interval: values.interval,
        },
        controller.signal,
      );

      if (!data.weather_available && data.routes.length > 0) {
        try {
          data = await hydrateAnalysisFromOpenMeteo(
            data,
            values.loadLb,
            controller.signal,
          );
        } catch {
          // Preserve backend routes even if browser weather fallback fails
        }
      }

      if (controller.signal.aborted) {
        throw new DOMException('Aborted', 'AbortError');
      }

      return {
        data,
        departureIso: values.departureIso,
        originPlace,
        destinationPlace,
        loadLb: values.loadLb,
      };
    },
    onSuccess: ({
      data,
      departureIso,
      originPlace,
      destinationPlace,
      loadLb,
    }) => {
      setBackendWaking(false);
      setErrorMessage(null);
      setSubmittedDepartureIso(departureIso);
      setAnalysisResult(data);
      setSelectedRouteId(
        data.recommended_route_id || data.routes[0]?.id || null,
      );

      const effectiveDep = data.effective_departure || departureIso;
      const nextKey = `${data.route_set_id ?? 'none'}:${loadLb}:${effectiveDep}`;
      const snapshot: HeatmapParamsSnapshot = {
        routeSetId: data.route_set_id,
        origin: originPlace,
        destination: destinationPlace,
        departure: effectiveDep,
        loadLb,
      };
      setHeatmapParams(snapshot);

      if (lastHeatmapKeyRef.current !== nextKey) {
        lastHeatmapKeyRef.current = nextKey;
        setHeatmapResult(null);
        triggerHeatmapFetch(snapshot);
      }
    },
    onError: (err) => {
      if ((err as Error).name === 'AbortError') {
        return;
      }
      if (err instanceof ApiClientError) {
        setErrorMessage(err.message);
      } else {
        setErrorMessage((err as Error).message || 'Unable to analyze routes.');
      }
    },
  });

  const handleMapLoad = useCallback(() => {
    setMapLoaded(true);
  }, []);

  const handleRetryHeatmap = useCallback(() => {
    if (heatmapParams) {
      triggerHeatmapFetch(heatmapParams);
    }
  }, [heatmapParams, triggerHeatmapFetch]);

  const departureAdjusted =
    analysisResult?.effective_departure &&
    submittedDepartureIso &&
    Math.abs(
      Date.parse(analysisResult.effective_departure) -
        Date.parse(submittedDepartureIso),
    ) > 1000;

  const allRoutesNoTravel =
    Boolean(analysisResult?.weather_available) &&
    (analysisResult?.routes.length ?? 0) > 0 &&
    Boolean(
      analysisResult?.routes.every(
        (route) => (route.summary_stats?.no_travel_miles ?? 0) > 0,
      ),
    );

  return (
    <div className="flex min-h-screen flex-col bg-slate-950 text-slate-100 lg:h-screen lg:flex-row lg:overflow-hidden">
      {/* Left Sidebar: Form & Route Results */}
      <aside className="flex w-full flex-col border-b border-slate-800 bg-slate-900/75 lg:w-[440px] lg:shrink-0 lg:border-b-0 lg:border-r lg:overflow-y-auto">
        <header className="border-b border-slate-800 px-5 py-4">
          <h1 className="text-lg font-bold tracking-tight text-white">
            Weather-Aware Truck Routing
          </h1>
          <p className="mt-0.5 text-xs text-slate-400">
            Compare 3 US driving corridors by wind, rain, snow, and load weight.
          </p>
        </header>

        <div className="space-y-5 p-5">
          <TripForm
            isLoading={analyzeMutation.isPending}
            onSubmit={(values) => {
              setErrorMessage(null);
              analyzeMutation.mutate(values);
            }}
          />

          {backendWaking ? (
            <div
              role="status"
              aria-live="polite"
              className="flex items-center gap-2.5 rounded-lg border border-sky-500/40 bg-sky-950/60 px-3.5 py-2.5 text-xs text-sky-200"
            >
              <span className="h-2 w-2 shrink-0 motion-safe:animate-pulse rounded-full bg-sky-400" />
              <span>Starting the backend, this can take up to a minute</span>
            </div>
          ) : null}

          {errorMessage ? (
            <div
              role="alert"
              className="flex items-start justify-between gap-3 rounded-lg border border-rose-500/40 bg-rose-950/60 px-3.5 py-2.5 text-xs text-rose-200"
            >
              <span>{errorMessage}</span>
              <button
                type="button"
                aria-label="Dismiss error"
                onClick={() => setErrorMessage(null)}
                className="font-semibold text-rose-300 hover:text-white"
              >
                ×
              </button>
            </div>
          ) : null}

          {analysisResult && !analysisResult.weather_available ? (
            <div className="rounded-lg border border-amber-500/40 bg-amber-950/50 px-3.5 py-2.5 text-xs text-amber-200">
              <strong className="font-semibold">Weather unavailable:</strong>{' '}
              Showing routes without weather risk scoring. Fastest route is
              recommended by travel time.
            </div>
          ) : null}

          {departureAdjusted && analysisResult?.effective_departure ? (
            <div className="rounded-lg border border-sky-500/40 bg-sky-950/50 px-3.5 py-2.5 text-xs text-sky-200">
              <strong className="font-semibold">
                Effective departure adjusted:
              </strong>{' '}
              Backend clamped past departure to{' '}
              {formatIsoForDisplay(analysisResult.effective_departure)}.
            </div>
          ) : null}

          {analysisResult && analysisResult.warnings.length > 0 ? (
            <div className="space-y-1 rounded-lg border border-amber-500/30 bg-amber-950/30 px-3.5 py-2.5 text-xs text-amber-200">
              {analysisResult.warnings.map((warning) => (
                <p key={warning}>• {warning}</p>
              ))}
            </div>
          ) : null}

          {analyzeMutation.isPending ? (
            <section
              aria-busy="true"
              aria-label="Analyzing routes"
              className="space-y-2.5 border-t border-slate-800 pt-4"
            >
              {[1, 2, 3].map((idx) => (
                <div
                  key={idx}
                  className="motion-safe:animate-pulse rounded-xl border border-slate-800 bg-slate-900/70 p-3.5"
                >
                  <div className="flex items-center justify-between">
                    <div className="h-3.5 w-44 rounded bg-slate-800" />
                    <div className="h-4 w-20 rounded bg-slate-800" />
                  </div>
                  <div className="mt-2 h-2.5 w-32 rounded bg-slate-800/80" />
                  <div className="mt-3 grid grid-cols-4 gap-1.5">
                    {[0, 1, 2, 3].map((col) => (
                      <div key={col} className="h-9 rounded bg-slate-950/80" />
                    ))}
                  </div>
                </div>
              ))}
            </section>
          ) : analysisResult ? (
            <section className="space-y-3 border-t border-slate-800 pt-4">
              {allRoutesNoTravel ? (
                <div
                  role="alert"
                  className="rounded-lg border-2 border-rose-500/70 bg-rose-950/75 p-3 text-xs text-rose-100 shadow-sm"
                >
                  <div className="font-bold uppercase tracking-wider text-rose-300">
                    Do not travel — consider delaying departure
                  </div>
                  <p className="mt-1 leading-relaxed text-rose-100/90">
                    Every route currently crosses No Travel weather conditions.
                    Try shifting departure to a later hour once severe weather
                    clears.
                  </p>
                </div>
              ) : null}

              <div className="rounded-lg border border-emerald-500/30 bg-emerald-950/30 p-3">
                <div className="text-[11px] font-semibold uppercase tracking-wider text-emerald-400">
                  Why Recommended Route Won
                </div>
                <p className="mt-1 text-xs leading-relaxed text-slate-200">
                  {analysisResult.recommendation_reason}
                </p>
              </div>

              <div className="space-y-2.5">
                {analysisResult.routes.map((route, idx) => (
                  <RouteCard
                    key={route.id}
                    route={route}
                    index={idx}
                    isSelected={route.id === selectedRouteId}
                    isRecommended={
                      route.id === analysisResult.recommended_route_id
                    }
                    onSelect={() => setSelectedRouteId(route.id)}
                  />
                ))}
              </div>
            </section>
          ) : null}
        </div>
      </aside>

      {/* Right Pane: Interactive Mapbox GL JS Map + Isolated Heatmap Slider */}
      <main className="relative flex h-[68vh] min-h-[500px] w-full shrink-0 flex-col lg:h-full lg:min-h-0 lg:flex-1">
        <Suspense
          fallback={
            <div className="flex h-full w-full items-center justify-center bg-slate-950 text-xs text-slate-400">
              Loading interactive map...
            </div>
          }
        >
          <RouteMap
            mapRef={mapRef}
            onMapLoad={handleMapLoad}
            mapLoaded={mapLoaded}
            analysis={analysisResult}
            selectedRouteId={selectedRouteId}
            onSelectRoute={setSelectedRouteId}
          />
          <HeatmapOverlay
            mapRef={mapRef}
            mapLoaded={mapLoaded}
            heatmap={heatmapResult}
            isLoading={heatmapLoading}
            error={heatmapError}
            onRetry={handleRetryHeatmap}
          />
        </Suspense>
      </main>
    </div>
  );
}

export default App;
