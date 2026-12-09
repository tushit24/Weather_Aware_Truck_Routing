import { useMemo, useState } from 'react';
import type { AnalyzeRoute, RiskLevel } from '../api/client';
import { getRouteColor, RISK_VISUALS } from '../utils/risk';
import { formatCheckpointEtaLocal } from '../utils/timezone';

interface RouteCardProps {
  route: AnalyzeRoute;
  index: number;
  isSelected: boolean;
  isRecommended: boolean;
  onSelect: () => void;
}

function formatDuration(seconds: number): string {
  const totalMins = Math.round(seconds / 60);
  const hours = Math.floor(totalMins / 60);
  const mins = totalMins % 60;
  return hours > 0 ? `${hours}h ${mins}m` : `${mins}m`;
}

export function RouteCard({
  route,
  index,
  isSelected,
  isRecommended,
  onSelect,
}: RouteCardProps) {
  const [showCheckpoints, setShowCheckpoints] = useState(false);
  const routeColor = getRouteColor(index);

  const lastCheckpoint =
    route.checkpoints.length > 0
      ? route.checkpoints[route.checkpoints.length - 1]
      : null;

  const arrivalLocal = lastCheckpoint
    ? formatCheckpointEtaLocal(
        lastCheckpoint.eta,
        lastCheckpoint.lat,
        lastCheckpoint.lng,
      )
    : null;

  // Risk-by-mile breakdown built directly from backend checkpoint weight_miles
  const riskSegments = useMemo(() => {
    const totals: Record<RiskLevel, number> = { 0: 0, 1: 0, 2: 0, 3: 0, 4: 0 };
    let totalWeight = 0;

    for (const cp of route.checkpoints) {
      if (cp.risk_level === null) continue;
      const w = cp.weight_miles ?? 0;
      totals[cp.risk_level] += w;
      totalWeight += w;
    }

    if (totalWeight <= 0) {
      return [];
    }

    return ([0, 1, 2, 3, 4] as RiskLevel[])
      .map((level) => ({
        level,
        miles: totals[level],
        pct: (totals[level] / totalWeight) * 100,
        visual: RISK_VISUALS[level],
      }))
      .filter((seg) => seg.miles > 0.05);
  }, [route.checkpoints]);

  return (
    <div
      role="button"
      tabIndex={0}
      aria-pressed={isSelected}
      onClick={onSelect}
      onKeyDown={(e) => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          onSelect();
        }
      }}
      className={`cursor-pointer rounded-xl border p-3.5 transition focus:outline-none focus:ring-2 focus:ring-sky-400/60 ${
        isSelected
          ? 'border-sky-400 bg-slate-800/90 ring-1 ring-sky-400/50'
          : 'border-slate-800 bg-slate-900/70 hover:border-slate-700 hover:bg-slate-900'
      }`}
    >
      <div className="flex items-start justify-between gap-2">
        <div className="flex items-start gap-2 min-w-0">
          <span
            className="mt-1.5 inline-block h-2.5 w-2.5 shrink-0 rounded-full"
            style={{ backgroundColor: routeColor }}
          />
          <div className="min-w-0">
            <div className="text-xs font-semibold text-white leading-snug">
              {route.label}
            </div>
            <div className="mt-0.5 text-[11px] text-slate-400">
              {route.distance_miles.toFixed(1)} mi ·{' '}
              {formatDuration(route.duration_seconds)}
              {arrivalLocal ? ` · Arrives ${arrivalLocal}` : ''}
            </div>
          </div>
        </div>
        {isRecommended ? (
          <span className="shrink-0 rounded bg-emerald-500/20 px-2 py-0.5 text-[10px] font-semibold uppercase text-emerald-300 border border-emerald-500/40">
            Recommended
          </span>
        ) : null}
      </div>

      {route.summary_stats ? (
        <>
          <div className="mt-2.5 grid grid-cols-4 gap-1.5 text-center text-[11px]">
            <div className="rounded bg-slate-950/80 px-1.5 py-1">
              <div className="text-slate-400">No Travel</div>
              <div className="font-semibold text-slate-100">
                {route.summary_stats.no_travel_miles.toFixed(1)} mi
              </div>
            </div>
            <div className="rounded bg-slate-950/80 px-1.5 py-1">
              <div className="text-slate-400">Severe</div>
              <div className="font-semibold text-rose-300">
                {route.summary_stats.severe_miles.toFixed(1)} mi
              </div>
            </div>
            <div className="rounded bg-slate-950/80 px-1.5 py-1">
              <div className="text-slate-400">High</div>
              <div className="font-semibold text-orange-300">
                {route.summary_stats.high_miles.toFixed(1)} mi
              </div>
            </div>
            <div className="rounded bg-slate-950/80 px-1.5 py-1">
              <div className="text-slate-400">Avg Risk</div>
              <div className="font-semibold text-slate-100">
                {route.summary_stats.avg_risk.toFixed(2)}
              </div>
            </div>
          </div>

          {riskSegments.length > 0 ? (
            <div className="mt-2.5">
              <div
                className="flex h-2.5 w-full overflow-hidden rounded-full bg-slate-950"
                aria-label="Risk by mile distribution"
              >
                {riskSegments.map((seg) => (
                  <div
                    key={seg.level}
                    className={seg.visual.barClass}
                    style={{ width: `${seg.pct}%` }}
                    title={`${seg.visual.label}: ${seg.miles.toFixed(1)} mi (${seg.pct.toFixed(0)}%)`}
                  />
                ))}
              </div>
              <div className="mt-1 flex flex-wrap gap-x-2.5 gap-y-0.5 text-[10px] text-slate-300">
                {riskSegments.map((seg) => (
                  <span key={seg.level}>
                    {seg.visual.label}: {seg.miles.toFixed(0)} mi
                  </span>
                ))}
              </div>
            </div>
          ) : null}
        </>
      ) : null}

      <div className="mt-2 flex items-center justify-between border-t border-slate-800/80 pt-2 text-[11px]">
        <span className="text-slate-400">
          {route.checkpoints.length} checkpoints
        </span>
        <button
          type="button"
          onClick={(e) => {
            e.stopPropagation();
            setShowCheckpoints((prev) => !prev);
          }}
          className="font-medium text-sky-400 hover:text-sky-300"
        >
          {showCheckpoints ? 'Hide checkpoints' : 'View checkpoints'}
        </button>
      </div>

      {showCheckpoints ? (
        <ul
          onClick={(e) => e.stopPropagation()}
          className="mt-2 max-h-48 space-y-1 overflow-y-auto border-t border-slate-800 pt-2 text-[11px]"
        >
          {route.checkpoints.map((cp, cpIdx) => {
            const visual =
              cp.risk_level !== null ? RISK_VISUALS[cp.risk_level] : null;
            return (
              <li
                key={`${cp.mile}-${cpIdx}`}
                className="flex items-center justify-between gap-2 rounded bg-slate-950/70 px-2 py-1"
              >
                <div>
                  <span className="font-medium text-slate-200">
                    Mi {cp.mile.toFixed(0)}
                  </span>{' '}
                  <span className="text-slate-400">
                    · {formatCheckpointEtaLocal(cp.eta, cp.lat, cp.lng)}
                  </span>
                </div>
                <span
                  className={`shrink-0 rounded border px-1.5 py-0.5 text-[10px] font-semibold ${
                    visual
                      ? visual.badgeClass
                      : 'border-slate-700 bg-slate-800 text-slate-300'
                  }`}
                >
                  {cp.risk_label ?? 'Unavailable'}
                </span>
              </li>
            );
          })}
        </ul>
      ) : null}
    </div>
  );
}
