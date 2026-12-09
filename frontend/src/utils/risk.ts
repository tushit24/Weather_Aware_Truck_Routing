import type { RiskLevel } from '../api/client';

export interface RiskVisual {
  level: RiskLevel;
  label: string;
  hex: string;
  barClass: string;
  badgeClass: string;
  strokeHex: string;
}

export const RISK_VISUALS: Record<RiskLevel, RiskVisual> = {
  0: {
    level: 0,
    label: 'Low',
    hex: '#22c55e',
    barClass: 'bg-green-500',
    badgeClass: 'bg-green-500/20 text-green-300 border-green-500/40',
    strokeHex: '#ffffff',
  },
  1: {
    level: 1,
    label: 'Moderate',
    hex: '#eab308',
    barClass: 'bg-yellow-500',
    badgeClass: 'bg-yellow-500/20 text-yellow-300 border-yellow-500/40',
    strokeHex: '#ffffff',
  },
  2: {
    level: 2,
    label: 'High',
    hex: '#f97316',
    barClass: 'bg-orange-500',
    badgeClass: 'bg-orange-500/20 text-orange-300 border-orange-500/40',
    strokeHex: '#ffffff',
  },
  3: {
    level: 3,
    label: 'Severe',
    hex: '#ef4444',
    barClass: 'bg-red-500',
    badgeClass: 'bg-red-500/20 text-red-300 border-red-500/40',
    strokeHex: '#ffffff',
  },
  4: {
    level: 4,
    label: 'No Travel',
    hex: '#111827',
    barClass: 'bg-gray-950 border border-white/60',
    badgeClass: 'bg-gray-950 text-white border-white/60',
    strokeHex: '#ffffff',
  },
};

export const ROUTE_COLORS = ['#38bdf8', '#a78bfa', '#2dd4bf'] as const;

export function getRouteColor(index: number): string {
  return ROUTE_COLORS[index % ROUTE_COLORS.length];
}

export function formatRouteDisplayName(routeId: string, index: number): string {
  const match = /^route-(\d+)$/i.exec(routeId.trim());
  return match ? `Route ${match[1]}` : `Route ${index + 1}`;
}
