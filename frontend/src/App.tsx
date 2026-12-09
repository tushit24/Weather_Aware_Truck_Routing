import { useEffect, useRef, useState } from 'react';
import { useMutation } from '@tanstack/react-query';
import {
  analyzeTrip,
  ApiClientError,
  fetchGeocode,
  warmUpHealth,
  type AnalyzeResponse,
  type Place,
} from './api/client';
import { TripForm, type TripFormValues } from './components/TripForm';
import { formatIsoForDisplay } from './utils/datetime';

function formatDuration(seconds: number): string {
  const totalMins = Math.round(seconds / 60);
  const hours = Math.floor(totalMins / 60);
  const mins = totalMins % 60;
  return hours > 0 ? `${hours}h ${mins}m` : `${mins}m`;
}

export function App() {
  const activeControllerRef = useRef<AbortController | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [submittedDepartureIso, setSubmittedDepartureIso] = useState<string | null>(null);
  const [analysisResult, setAnalysisResult] = useState<AnalyzeResponse | null>(null);
  const [showRawJson, setShowRawJson] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    void warmUpHealth(controller.signal);
    return () => controller.abort();
  }, []);

  const analyzeMutation = useMutation({
    mutationFn: async (values: TripFormValues) => {
      activeControllerRef.current?.abort();
      const controller = new AbortController();
      activeControllerRef.current = controller;

      let originPlace: Place | null = values.originPlace;
      if (!originPlace) {
        const matches = await fetchGeocode(values.originText, controller.signal);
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
        const matches = await fetchGeocode(values.destinationText, controller.signal);
        if (matches.length === 0) {
          throw new ApiClientError(
            `No US location matched destination "${values.destinationText}".`,
            'destination_not_found',
            404,
          );
        }
        destinationPlace = matches[0];
      }

      const data = await analyzeTrip(
        {
          origin: originPlace,
          destination: destinationPlace,
          departure: values.departureIso,
          load_lb: values.loadLb,
          interval: values.interval,
        },
        controller.signal,
      );

      if (controller.signal.aborted) {
        throw new DOMException('Aborted', 'AbortError');
      }

      return { data, departureIso: values.departureIso };
    },
    onSuccess: ({ data, departureIso }) => {
      setErrorMessage(null);
      setSubmittedDepartureIso(departureIso);
      setAnalysisResult(data);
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

  const departureAdjusted =
    analysisResult?.effective_departure &&
    submittedDepartureIso &&
    Math.abs(
      Date.parse(analysisResult.effective_departure) -
        Date.parse(submittedDepartureIso),
    ) > 1000;

  return (
    <div className="flex min-h-screen flex-col bg-slate-950 text-slate-100 lg:h-screen lg:flex-row lg:overflow-hidden">
      {/* Left Sidebar: Form & Results */}
      <aside className="flex w-full flex-col border-b border-slate-800 bg-slate-900/70 lg:w-[440px] lg:shrink-0 lg:border-b-0 lg:border-r lg:overflow-y-auto">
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
              Showing routes without weather risk scoring. Fastest route is recommended by travel time.
            </div>
          ) : null}

          {departureAdjusted && analysisResult?.effective_departure ? (
            <div className="rounded-lg border border-sky-500/40 bg-sky-950/50 px-3.5 py-2.5 text-xs text-sky-200">
              <strong className="font-semibold">Effective departure adjusted:</strong>{' '}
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

          {analysisResult ? (
            <section className="space-y-3 border-t border-slate-800 pt-4">
              <div className="rounded-lg border border-emerald-500/30 bg-emerald-950/30 p-3">
                <div className="text-[11px] font-semibold uppercase tracking-wider text-emerald-400">
                  Recommendation
                </div>
                <p className="mt-1 text-xs leading-relaxed text-slate-200">
                  {analysisResult.recommendation_reason}
                </p>
              </div>

              <div className="space-y-2.5">
                {analysisResult.routes.map((route) => {
                  const isRecommended =
                    route.id === analysisResult.recommended_route_id;
                  return (
                    <div
                      key={route.id}
                      className={`rounded-lg border p-3 ${
                        isRecommended
                          ? 'border-sky-500/60 bg-slate-800/80'
                          : 'border-slate-800 bg-slate-900/70'
                      }`}
                    >
                      <div className="flex items-start justify-between gap-2">
                        <div>
                          <div className="text-xs font-semibold text-white">
                            {route.label}
                          </div>
                          <div className="mt-0.5 text-[11px] text-slate-400">
                            {route.distance_miles.toFixed(1)} mi ·{' '}
                            {formatDuration(route.duration_seconds)} ·{' '}
                            {route.checkpoints.length} checkpoints
                          </div>
                        </div>
                        {isRecommended ? (
                          <span className="shrink-0 rounded bg-sky-500/20 px-2 py-0.5 text-[10px] font-semibold uppercase text-sky-300">
                            Recommended
                          </span>
                        ) : null}
                      </div>

                      {route.summary_stats ? (
                        <div className="mt-2 grid grid-cols-4 gap-1.5 text-center text-[11px]">
                          <div className="rounded bg-slate-950/70 px-1.5 py-1">
                            <div className="text-slate-400">No Travel</div>
                            <div className="font-semibold text-rose-300">
                              {route.summary_stats.no_travel_miles.toFixed(1)} mi
                            </div>
                          </div>
                          <div className="rounded bg-slate-950/70 px-1.5 py-1">
                            <div className="text-slate-400">Severe</div>
                            <div className="font-semibold text-orange-300">
                              {route.summary_stats.severe_miles.toFixed(1)} mi
                            </div>
                          </div>
                          <div className="rounded bg-slate-950/70 px-1.5 py-1">
                            <div className="text-slate-400">High</div>
                            <div className="font-semibold text-amber-300">
                              {route.summary_stats.high_miles.toFixed(1)} mi
                            </div>
                          </div>
                          <div className="rounded bg-slate-950/70 px-1.5 py-1">
                            <div className="text-slate-400">Avg Risk</div>
                            <div className="font-semibold text-slate-100">
                              {route.summary_stats.avg_risk.toFixed(2)}
                            </div>
                          </div>
                        </div>
                      ) : null}
                    </div>
                  );
                })}
              </div>

              <div>
                <button
                  type="button"
                  onClick={() => setShowRawJson((prev) => !prev)}
                  className="text-xs font-medium text-sky-400 hover:text-sky-300"
                >
                  {showRawJson ? 'Hide raw JSON payload' : 'Show raw JSON payload'}
                </button>
                {showRawJson ? (
                  <pre className="mt-2 max-h-64 overflow-auto rounded-lg border border-slate-800 bg-slate-950 p-3 text-[11px] text-slate-300">
                    {JSON.stringify(analysisResult, null, 2)}
                  </pre>
                ) : null}
              </div>
            </section>
          ) : null}
        </div>
      </aside>

      {/* Right Pane: Map Stub */}
      <main className="relative flex min-h-[340px] flex-1 items-center justify-center bg-slate-950 p-6 lg:min-h-0">
        <div className="max-w-md rounded-xl border border-dashed border-slate-700 bg-slate-900/50 p-6 text-center">
          <div className="text-xs font-semibold uppercase tracking-widest text-sky-400">
            Map Canvas Stub
          </div>
          <h2 className="mt-2 text-base font-semibold text-white">
            Interactive Corridor Map Coming Next
          </h2>
          <p className="mt-1.5 text-xs leading-relaxed text-slate-400">
            {analysisResult
              ? `Loaded ${analysisResult.routes.length} route(s) (route_set_id: ${analysisResult.route_set_id ?? 'none'}). Mapbox GL routes, checkpoint markers, and 0–48h heatmap layer will render here.`
              : 'Enter an origin, destination, departure time, and truck load weight on the left to analyze 3 routes and weather checkpoints.'}
          </p>
        </div>
      </main>
    </div>
  );
}

export default App;
