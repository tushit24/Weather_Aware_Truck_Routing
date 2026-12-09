import type { AnalyzeResponse, HeatmapResponse, RiskLevel } from '../api/client';

/**
 * Dev-only fixture with checkpoints across all 5 risk levels (0..4)
 * including a load-rule escalation, used when ?demo=1 in development mode.
 */
export const DEMO_ANALYSIS: AnalyzeResponse = {
  route_set_id: 'demo-route-set-1',
  effective_departure: '2026-12-10T12:00:00Z',
  weather_available: true,
  warnings: ['Demo mode active (?demo=1): displaying synthetic multi-risk corridor data.'],
  recommended_route_id: 'route-2',
  recommendation_reason:
    'Recommended Route 2 (via I-88 W, I-80) because it minimizes No Travel exposure (0.0 vs 200.0 mi on Route 1 (via I-80, I-76 W)).',
  routes: [
    {
      id: 'route-1',
      summary: 'I-80, I-76 W',
      label: 'Route 1 (via I-80, I-76 W · Fastest)',
      geometry: [
        [-87.6298, 41.8781],
        [-90.5787, 41.5236],
        [-93.6091, 41.6005],
        [-96.6852, 40.8136],
        [-100.7654, 41.1403],
        [-104.9903, 39.7392],
      ],
      distance_miles: 1000.0,
      duration_seconds: 55800,
      summary_stats: {
        no_travel_miles: 200.0,
        severe_miles: 200.0,
        high_miles: 200.0,
        moderate_miles: 200.0,
        low_miles: 200.0,
        avg_risk: 2.0,
        max_risk_level: 4,
        max_risk_label: 'No Travel',
      },
      checkpoints: [
        {
          lat: 41.8781,
          lng: -87.6298,
          mile: 0,
          weight_miles: 100,
          eta: '2026-12-10T12:00:00Z',
          weather: { wind_mph: 14.0, rain_in_hr: 0.0, snow_in_hr: 0.0 },
          risk_level: 0,
          risk_label: 'Low',
          reasons: [],
        },
        {
          lat: 41.5236,
          lng: -90.5787,
          mile: 200,
          weight_miles: 200,
          eta: '2026-12-10T15:00:00Z',
          weather: { wind_mph: 28.5, rain_in_hr: 0.14, snow_in_hr: 0.0 },
          risk_level: 1,
          risk_label: 'Moderate',
          reasons: ['Wind 28.5 mph: Moderate', 'Rain 0.14 in/hr: Moderate'],
        },
        {
          lat: 41.6005,
          lng: -93.6091,
          mile: 400,
          weight_miles: 200,
          eta: '2026-12-10T18:00:00Z',
          weather: { wind_mph: 38.0, rain_in_hr: 0.30, snow_in_hr: 0.0 },
          risk_level: 2,
          risk_label: 'High',
          reasons: ['Wind 38.0 mph: High', 'Rain 0.30 in/hr: High'],
        },
        {
          lat: 40.8136,
          lng: -96.6852,
          mile: 600,
          weight_miles: 200,
          eta: '2026-12-10T21:00:00Z',
          weather: { wind_mph: 42.0, rain_in_hr: 0.18, snow_in_hr: 0.0 },
          risk_level: 3,
          risk_label: 'Severe',
          reasons: [
            'Wind 42.0 mph (base High) escalated to Severe for load 42,000 lb (> 40,000 lb)',
            'Rain 0.18 in/hr: Moderate',
          ],
        },
        {
          lat: 41.1403,
          lng: -100.7654,
          mile: 800,
          weight_miles: 200,
          eta: '2026-12-11T00:00:00Z',
          weather: { wind_mph: 49.0, rain_in_hr: 0.0, snow_in_hr: 2.2 },
          risk_level: 4,
          risk_label: 'No Travel',
          reasons: [
            'Wind 49.0 mph (base Severe) escalated to No Travel for load 42,000 lb (> 30,000 lb)',
            'Snow 2.20 in/hr: Severe',
          ],
        },
        {
          lat: 39.7392,
          lng: -104.9903,
          mile: 1000,
          weight_miles: 100,
          eta: '2026-12-11T03:30:00Z',
          weather: { wind_mph: 16.0, rain_in_hr: 0.0, snow_in_hr: 0.0 },
          risk_level: 0,
          risk_label: 'Low',
          reasons: [],
        },
      ],
    },
    {
      id: 'route-2',
      summary: 'I-88 W, I-80',
      label: 'Route 2 (via I-88 W, I-80 · +28 mi, +1h 10m)',
      geometry: [
        [-87.6298, 41.8781],
        [-89.9, 41.85],
        [-93.2, 42.02],
        [-96.5, 41.3],
        [-100.5, 40.4],
        [-104.9903, 39.7392],
      ],
      distance_miles: 1028.0,
      duration_seconds: 60000,
      summary_stats: {
        no_travel_miles: 0.0,
        severe_miles: 0.0,
        high_miles: 0.0,
        moderate_miles: 257.0,
        low_miles: 771.0,
        avg_risk: 0.25,
        max_risk_level: 1,
        max_risk_label: 'Moderate',
      },
      checkpoints: [
        {
          lat: 41.8781,
          lng: -87.6298,
          mile: 0,
          weight_miles: 128.5,
          eta: '2026-12-10T12:00:00Z',
          weather: { wind_mph: 12.0, rain_in_hr: 0.0, snow_in_hr: 0.0 },
          risk_level: 0,
          risk_label: 'Low',
          reasons: [],
        },
        {
          lat: 41.85,
          lng: -89.9,
          mile: 257,
          weight_miles: 257,
          eta: '2026-12-10T16:00:00Z',
          weather: { wind_mph: 27.0, rain_in_hr: 0.05, snow_in_hr: 0.0 },
          risk_level: 1,
          risk_label: 'Moderate',
          reasons: ['Wind 27.0 mph: Moderate'],
        },
        {
          lat: 42.02,
          lng: -93.2,
          mile: 514,
          weight_miles: 257,
          eta: '2026-12-10T20:00:00Z',
          weather: { wind_mph: 18.0, rain_in_hr: 0.0, snow_in_hr: 0.0 },
          risk_level: 0,
          risk_label: 'Low',
          reasons: [],
        },
        {
          lat: 40.4,
          lng: -100.5,
          mile: 771,
          weight_miles: 257,
          eta: '2026-12-11T00:00:00Z',
          weather: { wind_mph: 14.0, rain_in_hr: 0.0, snow_in_hr: 0.0 },
          risk_level: 0,
          risk_label: 'Low',
          reasons: [],
        },
        {
          lat: 39.7392,
          lng: -104.9903,
          mile: 1028,
          weight_miles: 128.5,
          eta: '2026-12-11T04:40:00Z',
          weather: { wind_mph: 11.0, rain_in_hr: 0.0, snow_in_hr: 0.0 },
          risk_level: 0,
          risk_label: 'Low',
          reasons: [],
        },
      ],
    },
    {
      id: 'route-3',
      summary: 'I-55 S, I-70 W',
      label: 'Route 3 (via I-55 S, I-70 W · +95 mi, +2h 15m)',
      geometry: [
        [-87.6298, 41.8781],
        [-89.6501, 39.7817],
        [-94.5786, 39.0997],
        [-99.3268, 38.8792],
        [-104.9903, 39.7392],
      ],
      distance_miles: 1095.0,
      duration_seconds: 63900,
      summary_stats: {
        no_travel_miles: 0.0,
        severe_miles: 273.75,
        high_miles: 0.0,
        moderate_miles: 0.0,
        low_miles: 821.25,
        avg_risk: 0.75,
        max_risk_level: 3,
        max_risk_label: 'Severe',
      },
      checkpoints: [
        {
          lat: 41.8781,
          lng: -87.6298,
          mile: 0,
          weight_miles: 136.875,
          eta: '2026-12-10T12:00:00Z',
          weather: { wind_mph: 12.0, rain_in_hr: 0.0, snow_in_hr: 0.0 },
          risk_level: 0,
          risk_label: 'Low',
          reasons: [],
        },
        {
          lat: 39.7817,
          lng: -89.6501,
          mile: 273.75,
          weight_miles: 273.75,
          eta: '2026-12-10T16:30:00Z',
          weather: { wind_mph: 20.0, rain_in_hr: 0.0, snow_in_hr: 0.0 },
          risk_level: 0,
          risk_label: 'Low',
          reasons: [],
        },
        {
          lat: 39.0997,
          lng: -94.5786,
          mile: 547.5,
          weight_miles: 273.75,
          eta: '2026-12-10T21:00:00Z',
          weather: { wind_mph: 22.0, rain_in_hr: 0.65, snow_in_hr: 0.0 },
          risk_level: 3,
          risk_label: 'Severe',
          reasons: ['Rain 0.65 in/hr: Severe'],
        },
        {
          lat: 38.8792,
          lng: -99.3268,
          mile: 821.25,
          weight_miles: 273.75,
          eta: '2026-12-11T01:30:00Z',
          weather: { wind_mph: 15.0, rain_in_hr: 0.0, snow_in_hr: 0.0 },
          risk_level: 0,
          risk_label: 'Low',
          reasons: [],
        },
        {
          lat: 39.7392,
          lng: -104.9903,
          mile: 1095.0,
          weight_miles: 136.875,
          eta: '2026-12-11T05:45:00Z',
          weather: { wind_mph: 10.0, rain_in_hr: 0.0, snow_in_hr: 0.0 },
          risk_level: 0,
          risk_label: 'Low',
          reasons: [],
        },
      ],
    },
  ],
};

export const DEMO_HEATMAP: HeatmapResponse = (() => {
  // Corridor points demonstrating:
  // - calm corridor (0)
  // - 4 neighboring Moderate points in eastern IA (-91.1..-90.5, 41.6)
  // - 1 isolated Severe point in western NE (-101.0, 41.1)
  // - 1 isolated No Travel point in central NE (-98.0, 40.8)
  const points: [number, number][] = [
    [41.88, -87.63],
    [41.78, -88.45],
    [41.68, -89.30],
    // 4 neighboring Moderate points (~12 mi spacing)
    [41.62, -90.50],
    [41.60, -90.70],
    [41.58, -90.90],
    [41.56, -91.10],
    // Calm stretch across central IA & eastern NE
    [41.60, -93.61],
    [41.26, -95.93],
    // Isolated No Travel point
    [40.82, -98.00],
    // Calm gap
    [40.95, -99.40],
    // Isolated Severe point
    [41.14, -101.00],
    // Calm western stretch into Denver
    [40.40, -102.90],
    [39.74, -104.99],
  ];

  const baseOverall: RiskLevel[] = [
    0, 0, 0,
    1, 1, 1, 1, // 4 neighboring Moderate
    0, 0,
    4,          // isolated No Travel
    0,
    3,          // isolated Severe
    0, 0,
  ];
  const baseWind: RiskLevel[] = [
    0, 0, 0,
    1, 1, 1, 1,
    0, 0,
    4,
    0,
    3,
    0, 0,
  ];
  const baseRain: RiskLevel[] = [
    0, 0, 0,
    1, 0, 1, 0,
    0, 0,
    2,
    0,
    1,
    0, 0,
  ];
  const baseSnow: RiskLevel[] = [
    0, 0, 0,
    0, 0, 0, 0,
    0, 0,
    3,
    0,
    0,
    0, 0,
  ];

  // Produce 49 frames with slight spatial drift over time so scrubbing shows movement
  const frames: (RiskLevel | null)[][] = [];
  const windFrames: (RiskLevel | null)[][] = [];
  const rainFrames: (RiskLevel | null)[][] = [];
  const snowFrames: (RiskLevel | null)[][] = [];

  for (let h = 0; h < 49; h++) {
    const shift = Math.floor(h / 12) % 2;
    frames.push(
      baseOverall.map((lvl, idx) =>
        shift === 1 && idx === 10 ? 2 : lvl,
      ),
    );
    windFrames.push([...baseWind]);
    rainFrames.push([...baseRain]);
    snowFrames.push([...baseSnow]);
  }

  return {
    route_set_id: 'demo-route-set-1',
    start_time: '2026-12-10T12:00:00Z',
    effective_departure: '2026-12-10T12:00:00Z',
    timing_note:
      'Demo heatmap frame h covers start_time + h hours (no temporal interpolation).',
    hours: 49,
    point_count: points.length,
    points,
    frames,
    condition_frames: {
      wind: windFrames,
      rain: rainFrames,
      snow: snowFrames,
    },
    warnings: [],
    weather_available: true,
  };
})();
