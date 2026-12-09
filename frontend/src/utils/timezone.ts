import tzLookup from 'tz-lookup';

export function getTimezoneForCoord(lat: number, lng: number): string {
  try {
    return tzLookup(lat, lng) || 'UTC';
  } catch {
    return 'UTC';
  }
}

export function formatCheckpointEtaLocal(
  etaIso: string,
  lat: number,
  lng: number,
): string {
  const dt = new Date(etaIso);
  if (Number.isNaN(dt.getTime())) {
    return etaIso;
  }

  const timeZone = getTimezoneForCoord(lat, lng);
  try {
    return new Intl.DateTimeFormat('en-US', {
      timeZone,
      month: 'short',
      day: 'numeric',
      hour: 'numeric',
      minute: '2-digit',
      timeZoneName: 'short',
    }).format(dt);
  } catch {
    return new Intl.DateTimeFormat('en-US', {
      timeZone: 'UTC',
      month: 'short',
      day: 'numeric',
      hour: 'numeric',
      minute: '2-digit',
      timeZoneName: 'short',
    }).format(dt);
  }
}
