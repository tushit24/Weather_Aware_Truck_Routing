import { useMemo, useState } from 'react';
import type { Place, SamplingInterval } from '../api/client';
import {
  formatLocalDatetimeInput,
  getBrowserTimezoneLabel,
  localDatetimeToOffsetIso,
} from '../utils/datetime';
import { PlaceAutocomplete } from './PlaceAutocomplete';

export interface TripFormValues {
  originText: string;
  originPlace: Place | null;
  destinationText: string;
  destinationPlace: Place | null;
  departureIso: string;
  loadLb: number;
  interval: SamplingInterval;
}

interface TripFormProps {
  isLoading: boolean;
  onSubmit: (values: TripFormValues) => void;
}

const MIN_LOAD_LB = 1;
const MAX_LOAD_LB = 150000;

export function TripForm({ isLoading, onSubmit }: TripFormProps) {
  const { defaultDeparture, minDeparture, maxDeparture, tzLabel } =
    useMemo(() => {
      const now = new Date();
      const def = new Date(now.getTime() + 60 * 60 * 1000);
      def.setMinutes(0, 0, 0);
      if (def.getTime() < now.getTime()) {
        def.setHours(def.getHours() + 1);
      }
      const max = new Date(now.getTime() + 15 * 24 * 60 * 60 * 1000);
      return {
        defaultDeparture: formatLocalDatetimeInput(def),
        minDeparture: formatLocalDatetimeInput(now),
        maxDeparture: formatLocalDatetimeInput(max),
        tzLabel: getBrowserTimezoneLabel(now),
      };
    }, []);

  const [originText, setOriginText] = useState('');
  const [originPlace, setOriginPlace] = useState<Place | null>(null);
  const [destinationText, setDestinationText] = useState('');
  const [destinationPlace, setDestinationPlace] = useState<Place | null>(null);
  const [departureLocal, setDepartureLocal] = useState(defaultDeparture);
  const [loadWeightRaw, setLoadWeightRaw] = useState('40000');
  const [interval, setInterval] = useState<SamplingInterval>('auto');

  const [originError, setOriginError] = useState<string | null>(null);
  const [destError, setDestError] = useState<string | null>(null);
  const [departureError, setDepartureError] = useState<string | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);

  function validateLoad(raw: string): number | null {
    const trimmed = raw.trim();
    if (!trimmed) {
      setLoadError('Load weight is required.');
      return null;
    }
    if (!/^\d+$/.test(trimmed)) {
      setLoadError('Enter a whole integer weight in lb (no decimals).');
      return null;
    }
    const parsed = Number.parseInt(trimmed, 10);
    if (parsed < MIN_LOAD_LB || parsed > MAX_LOAD_LB) {
      setLoadError(
        `Load weight must be between ${MIN_LOAD_LB.toLocaleString()} and ${MAX_LOAD_LB.toLocaleString()} lb.`,
      );
      return null;
    }
    setLoadError(null);
    return parsed;
  }

  function handleSubmit(e: React.FormEvent) {
    e.preventDefault();

    let hasError = false;
    if (originText.trim().length < 3 && !originPlace) {
      setOriginError('Enter at least 3 characters or choose a US location.');
      hasError = true;
    } else {
      setOriginError(null);
    }

    if (destinationText.trim().length < 3 && !destinationPlace) {
      setDestError('Enter at least 3 characters or choose a US location.');
      hasError = true;
    } else {
      setDestError(null);
    }

    let departureIso = '';
    try {
      departureIso = localDatetimeToOffsetIso(departureLocal);
      setDepartureError(null);
    } catch (err) {
      setDepartureError((err as Error).message);
      hasError = true;
    }

    const parsedLoad = validateLoad(loadWeightRaw);
    if (parsedLoad === null) {
      hasError = true;
    }

    if (hasError || parsedLoad === null) {
      return;
    }

    onSubmit({
      originText: originText.trim(),
      originPlace,
      destinationText: destinationText.trim(),
      destinationPlace,
      departureIso,
      loadLb: parsedLoad,
      interval,
    });
  }

  return (
    <form onSubmit={handleSubmit} className="space-y-4">
      <PlaceAutocomplete
        label="Origin"
        placeholder="e.g. Chicago, IL"
        value={originText}
        selectedPlace={originPlace}
        onTextChange={(txt) => {
          setOriginText(txt);
          if (originError) setOriginError(null);
        }}
        onSelectPlace={setOriginPlace}
        disabled={isLoading}
        error={originError}
      />

      <PlaceAutocomplete
        label="Destination"
        placeholder="e.g. Denver, CO"
        value={destinationText}
        selectedPlace={destinationPlace}
        onTextChange={(txt) => {
          setDestinationText(txt);
          if (destError) setDestError(null);
        }}
        onSelectPlace={setDestinationPlace}
        disabled={isLoading}
        error={destError}
      />

      <div>
        <div className="mb-1 flex items-center justify-between gap-2">
          <label
            htmlFor="departure-input"
            className="text-xs font-semibold uppercase tracking-wide text-slate-300"
          >
            Departure
          </label>
          <span className="text-[11px] text-slate-400">Times in {tzLabel}</span>
        </div>
        <input
          id="departure-input"
          type="datetime-local"
          value={departureLocal}
          min={minDeparture}
          max={maxDeparture}
          disabled={isLoading}
          onChange={(e) => {
            setDepartureLocal(e.target.value);
            if (departureError) setDepartureError(null);
          }}
          className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-slate-100 focus:border-sky-500 focus:outline-none focus:ring-2 focus:ring-sky-500/30 disabled:opacity-60"
        />
        {departureError ? (
          <p className="mt-1 text-xs text-rose-400">{departureError}</p>
        ) : null}
      </div>

      <div className="grid grid-cols-2 gap-3">
        <div>
          <label
            htmlFor="load-weight-input"
            className="mb-1 block text-xs font-semibold uppercase tracking-wide text-slate-300"
          >
            Load Weight (lb)
          </label>
          <input
            id="load-weight-input"
            type="number"
            inputMode="numeric"
            step={1}
            min={MIN_LOAD_LB}
            max={MAX_LOAD_LB}
            value={loadWeightRaw}
            disabled={isLoading}
            onChange={(e) => {
              setLoadWeightRaw(e.target.value);
              validateLoad(e.target.value);
            }}
            className={`w-full rounded-lg border bg-slate-900 px-3 py-2 text-sm text-slate-100 focus:outline-none focus:ring-2 ${
              loadError
                ? 'border-rose-500 focus:ring-rose-500/40'
                : 'border-slate-700 focus:border-sky-500 focus:ring-sky-500/30'
            } disabled:opacity-60`}
          />
          {loadError ? (
            <p className="mt-1 text-xs text-rose-400">{loadError}</p>
          ) : null}
        </div>

        <div>
          <label
            htmlFor="interval-select"
            className="mb-1 block text-xs font-semibold uppercase tracking-wide text-slate-300"
          >
            Sample Interval
          </label>
          <select
            id="interval-select"
            value={interval}
            disabled={isLoading}
            onChange={(e) => {
              const val = e.target.value;
              setInterval(
                val === 'auto' ? 'auto' : (Number(val) as 10 | 25 | 50),
              );
            }}
            className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-slate-100 focus:border-sky-500 focus:outline-none focus:ring-2 focus:ring-sky-500/30 disabled:opacity-60"
          >
            <option value="auto">Auto (10 / 25 / 50 mi)</option>
            <option value={10}>10 miles</option>
            <option value={25}>25 miles</option>
            <option value={50}>50 miles</option>
          </select>
        </div>
      </div>

      <button
        type="submit"
        disabled={isLoading}
        className="w-full rounded-lg bg-sky-500 px-4 py-2.5 text-sm font-semibold text-slate-950 transition hover:bg-sky-400 focus:outline-none focus:ring-2 focus:ring-sky-400/50 disabled:cursor-not-allowed disabled:bg-slate-700 disabled:text-slate-400"
      >
        {isLoading ? 'Analyzing Routes & Weather...' : 'Analyze Routes'}
      </button>
    </form>
  );
}
