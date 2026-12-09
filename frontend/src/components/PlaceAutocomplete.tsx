import { useEffect, useId, useState } from 'react';
import { fetchGeocode, type Place } from '../api/client';

interface PlaceAutocompleteProps {
  label: string;
  placeholder: string;
  value: string;
  selectedPlace: Place | null;
  onTextChange: (text: string) => void;
  onSelectPlace: (place: Place | null) => void;
  disabled?: boolean;
  error?: string | null;
}

export function PlaceAutocomplete({
  label,
  placeholder,
  value,
  selectedPlace,
  onTextChange,
  onSelectPlace,
  disabled = false,
  error = null,
}: PlaceAutocompleteProps) {
  const inputId = useId();
  const [suggestions, setSuggestions] = useState<Place[]>([]);
  const [isSearching, setIsSearching] = useState(false);
  const [isOpen, setIsOpen] = useState(false);

  useEffect(() => {
    const trimmed = value.trim();
    if (selectedPlace || trimmed.length < 3) {
      setSuggestions([]);
      setIsSearching(false);
      return;
    }

    const controller = new AbortController();
    setIsSearching(true);

    const timer = window.setTimeout(async () => {
      try {
        const results = await fetchGeocode(trimmed, controller.signal);
        if (!controller.signal.aborted) {
          setSuggestions(results);
          setIsOpen(true);
        }
      } catch (err) {
        if (
          (err as Error).name !== 'AbortError' &&
          !controller.signal.aborted
        ) {
          setSuggestions([]);
        }
      } finally {
        if (!controller.signal.aborted) {
          setIsSearching(false);
        }
      }
    }, 300);

    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [value, selectedPlace]);

  return (
    <div className="relative">
      <div className="flex items-center justify-between mb-1">
        <label
          htmlFor={inputId}
          className="block text-xs font-semibold uppercase tracking-wide text-slate-300"
        >
          {label}
        </label>
        {selectedPlace ? (
          <span className="text-[11px] font-medium text-emerald-400">
            Coordinates locked
          </span>
        ) : null}
      </div>

      <div className="relative">
        <input
          id={inputId}
          type="text"
          value={value}
          disabled={disabled}
          placeholder={placeholder}
          autoComplete="off"
          onFocus={() => {
            if (suggestions.length > 0 && !selectedPlace) {
              setIsOpen(true);
            }
          }}
          onBlur={() => {
            window.setTimeout(() => setIsOpen(false), 150);
          }}
          onChange={(e) => {
            onSelectPlace(null);
            onTextChange(e.target.value);
          }}
          className={`w-full rounded-lg border bg-slate-900 px-3 py-2 text-sm text-slate-100 placeholder-slate-500 focus:outline-none focus:ring-2 ${
            error
              ? 'border-rose-500 focus:ring-rose-500/40'
              : 'border-slate-700 focus:border-sky-500 focus:ring-sky-500/30'
          } disabled:opacity-60`}
        />
        {isSearching ? (
          <span className="absolute right-3 top-2.5 text-xs text-slate-400">
            ...
          </span>
        ) : null}
      </div>

      {error ? <p className="mt-1 text-xs text-rose-400">{error}</p> : null}

      {isOpen && suggestions.length > 0 && !selectedPlace ? (
        <ul
          role="listbox"
          className="absolute z-30 mt-1 max-h-56 w-full overflow-y-auto rounded-lg border border-slate-700 bg-slate-900 shadow-xl"
        >
          {suggestions.map((place) => (
            <li key={`${place.name}-${place.lat}-${place.lng}`}>
              <button
                type="button"
                onMouseDown={(e) => {
                  e.preventDefault();
                  onSelectPlace(place);
                  onTextChange(place.name);
                  setSuggestions([]);
                  setIsOpen(false);
                }}
                className="flex w-full flex-col px-3 py-2 text-left text-sm text-slate-100 hover:bg-slate-800"
              >
                <span className="font-medium">{place.name}</span>
                <span className="text-xs text-slate-400">
                  {place.lat.toFixed(4)}, {place.lng.toFixed(4)}
                </span>
              </button>
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}
