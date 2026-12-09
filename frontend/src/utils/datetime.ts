function pad2(n: number): string {
  return String(n).padStart(2, '0');
}

export function formatLocalDatetimeInput(date: Date): string {
  const year = date.getFullYear();
  const month = pad2(date.getMonth() + 1);
  const day = pad2(date.getDate());
  const hours = pad2(date.getHours());
  const minutes = pad2(date.getMinutes());
  return `${year}-${month}-${day}T${hours}:${minutes}`;
}

export function getUtcOffsetString(date: Date): string {
  const offsetMinutes = -date.getTimezoneOffset();
  const sign = offsetMinutes >= 0 ? '+' : '-';
  const absMins = Math.abs(offsetMinutes);
  const hh = pad2(Math.floor(absMins / 60));
  const mm = pad2(absMins % 60);
  return `${sign}${hh}:${mm}`;
}

export function getBrowserTimezoneLabel(date = new Date()): string {
  const offsetStr = `UTC${getUtcOffsetString(date)}`;
  try {
    const parts = new Intl.DateTimeFormat('en-US', {
      timeZoneName: 'short',
    }).formatToParts(date);
    const tzPart = parts.find((p) => p.type === 'timeZoneName')?.value;
    if (tzPart && !tzPart.startsWith('GMT')) {
      return `${tzPart}, ${offsetStr}`;
    }
  } catch {
    // Fallback to UTC offset only
  }
  return offsetStr;
}

export function localDatetimeToOffsetIso(localValue: string): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})$/.exec(
    localValue.trim(),
  );
  if (!match) {
    throw new Error('Please choose a valid departure date and time.');
  }
  const [, y, m, d, hh, mm] = match;
  const localDate = new Date(
    Number(y),
    Number(m) - 1,
    Number(d),
    Number(hh),
    Number(mm),
    0,
    0,
  );
  if (Number.isNaN(localDate.getTime())) {
    throw new Error('Invalid departure date and time.');
  }
  const offset = getUtcOffsetString(localDate);
  return `${y}-${m}-${d}T${hh}:${mm}:00${offset}`;
}

export interface DepartureBounds {
  defaultDeparture: string;
  minDeparture: string;
  maxDeparture: string;
}

export function getDepartureBounds(now = new Date()): DepartureBounds {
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
  };
}

export function formatIsoForDisplay(isoString: string): string {
  const dt = new Date(isoString);
  if (Number.isNaN(dt.getTime())) {
    return isoString;
  }
  return `${dt.toLocaleString()} (${isoString})`;
}
