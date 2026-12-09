"""Pure, framework-free geospatial geometry helpers for [lng, lat] polylines."""

import math
from bisect import bisect_right
from collections.abc import Sequence
from dataclasses import dataclass

EARTH_RADIUS_MILES = 3958.7613

Coord = Sequence[float]


@dataclass(frozen=True)
class ResampledPoint:
    """A point sampled along a polyline at a cumulative distance from start."""

    point: list[float]
    distance_from_start: float

    @property
    def lng(self) -> float:
        return self.point[0]

    @property
    def lat(self) -> float:
        return self.point[1]


def haversine(p1: Coord, p2: Coord) -> float:
    """Return great-circle distance in miles between two [lng, lat] coordinates."""
    lng1, lat1 = math.radians(p1[0]), math.radians(p1[1])
    lng2, lat2 = math.radians(p2[0]), math.radians(p2[1])

    dlng = lng2 - lng1
    dlat = lat2 - lat1
    a = (
        math.sin(dlat / 2.0) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin(dlng / 2.0) ** 2
    )
    c = 2.0 * math.asin(min(1.0, math.sqrt(a)))
    return EARTH_RADIUS_MILES * c


def cumulative_distances(coords: Sequence[Coord]) -> list[float]:
    """Return cumulative distance in miles at each vertex of a [lng, lat] polyline."""
    if not coords:
        return []
    distances = [0.0]
    for i in range(1, len(coords)):
        distances.append(distances[-1] + haversine(coords[i - 1], coords[i]))
    return distances


def interpolate_point_at_distance(
    coords: Sequence[Coord],
    distance_miles: float,
    cum_dists: Sequence[float] | None = None,
) -> list[float]:
    """Interpolate a [lng, lat] point at ``distance_miles`` along ``coords`` using bisect."""
    if not coords:
        raise ValueError("coords must contain at least one point")
    if len(coords) == 1 or distance_miles <= 0.0:
        return [float(coords[0][0]), float(coords[0][1])]

    dists = list(cum_dists) if cum_dists is not None else cumulative_distances(coords)
    if len(dists) != len(coords):
        raise ValueError("cum_dists must have the same length as coords")

    total = dists[-1]
    if distance_miles >= total:
        return [float(coords[-1][0]), float(coords[-1][1])]

    idx = bisect_right(dists, distance_miles) - 1
    idx = max(0, min(idx, len(coords) - 2))

    d0, d1 = dists[idx], dists[idx + 1]
    span = d1 - d0
    if span <= 0.0:
        return [float(coords[idx][0]), float(coords[idx][1])]

    t = (distance_miles - d0) / span
    lng = coords[idx][0] + t * (coords[idx + 1][0] - coords[idx][0])
    lat = coords[idx][1] + t * (coords[idx + 1][1] - coords[idx][1])
    return [float(lng), float(lat)]


def resample_every_n_miles(
    coords: Sequence[Coord],
    interval_miles: float,
) -> list[ResampledPoint]:
    """Sample points every ``interval_miles`` along ``coords``, including endpoints."""
    if interval_miles <= 0:
        raise ValueError(f"interval_miles must be positive, got {interval_miles}")
    if not coords:
        raise ValueError("coords must contain at least one point")

    dists = cumulative_distances(coords)
    total = dists[-1]

    samples = [
        ResampledPoint(
            point=[float(coords[0][0]), float(coords[0][1])],
            distance_from_start=0.0,
        )
    ]
    if total == 0.0:
        return samples

    target = float(interval_miles)
    while target < total - 1e-6:
        pt = interpolate_point_at_distance(coords, target, cum_dists=dists)
        samples.append(ResampledPoint(point=pt, distance_from_start=target))
        target += float(interval_miles)

    samples.append(
        ResampledPoint(
            point=[float(coords[-1][0]), float(coords[-1][1])],
            distance_from_start=float(total),
        )
    )
    return samples


def initial_bearing_radians(p1: Coord, p2: Coord) -> float:
    """Return initial spherical bearing in radians from ``p1`` to ``p2`` ([lng, lat])."""
    lng1, lat1 = math.radians(p1[0]), math.radians(p1[1])
    lng2, lat2 = math.radians(p2[0]), math.radians(p2[1])
    dlng = lng2 - lng1

    y = math.sin(dlng) * math.cos(lat2)
    x = math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(dlng)
    return math.atan2(y, x)


def destination_point(origin: Coord, bearing_rad: float, distance_miles: float) -> list[float]:
    """Compute [lng, lat] after traveling ``distance_miles`` at ``bearing_rad``."""
    if distance_miles == 0.0:
        return [float(origin[0]), float(origin[1])]

    lng1 = math.radians(origin[0])
    lat1 = math.radians(origin[1])
    angular_dist = distance_miles / EARTH_RADIUS_MILES

    lat2 = math.asin(
        math.sin(lat1) * math.cos(angular_dist)
        + math.cos(lat1) * math.sin(angular_dist) * math.cos(bearing_rad)
    )
    lng2 = lng1 + math.atan2(
        math.sin(bearing_rad) * math.sin(angular_dist) * math.cos(lat1),
        math.cos(angular_dist) - math.sin(lat1) * math.sin(lat2),
    )
    return [math.degrees(lng2), math.degrees(lat2)]


def perpendicular_offset(
    p1: Coord,
    p2: Coord,
    offset_miles: float,
    base_point: Coord | None = None,
) -> list[float]:
    """Return a [lng, lat] point offset perpendicular to the bearing from ``p1`` to ``p2``.

    Positive ``offset_miles`` offsets +90 degrees (right of direction p1->p2);
    negative ``offset_miles`` offsets -90 degrees (left of direction p1->p2).
    Defaults ``base_point`` to the midpoint between ``p1`` and ``p2``.
    """
    anchor = (
        [float(base_point[0]), float(base_point[1])]
        if base_point is not None
        else [float((p1[0] + p2[0]) / 2.0), float((p1[1] + p2[1]) / 2.0)]
    )
    if offset_miles == 0.0:
        return anchor

    bearing = initial_bearing_radians(p1, p2)
    perp_bearing = bearing + (math.pi / 2.0 if offset_miles > 0 else -math.pi / 2.0)
    return destination_point(anchor, perp_bearing, abs(offset_miles))


def _sample_by_distance(
    coords: Sequence[Coord],
    step_miles: float,
    max_samples: int,
) -> list[list[float]]:
    if not coords:
        return []
    dists = cumulative_distances(coords)
    total = dists[-1]
    if total <= 0.0 or max_samples <= 1:
        return [[float(coords[0][0]), float(coords[0][1])]]

    num_intervals = min(max_samples - 1, max(1, math.ceil(total / step_miles)))
    return [
        interpolate_point_at_distance(coords, total * (i / num_intervals), cum_dists=dists)
        for i in range(num_intervals + 1)
    ]


def _has_point_within(
    target: Coord,
    candidates: Sequence[Coord],
    tolerance_miles: float,
    lat_deg_tol: float,
    lng_deg_tol: float,
) -> bool:
    tlng, tlat = target[0], target[1]
    for pt in candidates:
        if abs(tlng - pt[0]) <= lng_deg_tol and abs(tlat - pt[1]) <= lat_deg_tol:
            if haversine(target, pt) <= tolerance_miles:
                return True
    return False


def geometry_overlap_ratio(
    geom_a: Sequence[Coord],
    geom_b: Sequence[Coord],
    tolerance_miles: float = 1.0,
    step_miles: float = 5.0,
    max_samples: int = 300,
) -> float:
    """Estimate symmetric overlap ratio [0.0, 1.0] between two [lng, lat] polylines.

    Samples each polyline by distance roughly every ``step_miles`` (capped at
    ``max_samples`` points) and checks whether points fall within
    ``tolerance_miles`` of the other route.
    """
    if not geom_a or not geom_b:
        return 0.0

    pts_a = _sample_by_distance(geom_a, step_miles=step_miles, max_samples=max_samples)
    pts_b = _sample_by_distance(geom_b, step_miles=step_miles, max_samples=max_samples)

    lat_deg_tol = tolerance_miles / 68.0
    # Conservative lng degree window (valid up to ~70 deg latitude)
    lng_deg_tol = tolerance_miles / 23.0

    matches_a = sum(
        1 for pa in pts_a if _has_point_within(pa, pts_b, tolerance_miles, lat_deg_tol, lng_deg_tol)
    )
    matches_b = sum(
        1 for pb in pts_b if _has_point_within(pb, pts_a, tolerance_miles, lat_deg_tol, lng_deg_tol)
    )
    return max(matches_a / len(pts_a), matches_b / len(pts_b))


def _perpendicular_distance_miles(point: Coord, start: Coord, end: Coord) -> float:
    mid_lat_rad = math.radians((start[1] + end[1]) / 2.0)
    kx = 69.172 * math.cos(mid_lat_rad)
    ky = 69.0

    ax, ay = start[0] * kx, start[1] * ky
    bx, by = end[0] * kx, end[1] * ky
    px, py = point[0] * kx, point[1] * ky

    dx, dy = bx - ax, by - ay
    len_sq = dx * dx + dy * dy
    if len_sq <= 0.0:
        return math.hypot(px - ax, py - ay)

    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / len_sq))
    proj_x = ax + t * dx
    proj_y = ay + t * dy
    return math.hypot(px - proj_x, py - proj_y)


def _rdp_indices(coords: Sequence[Coord], tolerance_miles: float) -> list[int]:
    n = len(coords)
    keep = [False] * n
    keep[0] = True
    keep[-1] = True

    stack: list[tuple[int, int]] = [(0, n - 1)]
    while stack:
        start_idx, end_idx = stack.pop()
        if end_idx - start_idx <= 1:
            continue

        start_pt = coords[start_idx]
        end_pt = coords[end_idx]
        max_dist = -1.0
        max_idx = -1
        for i in range(start_idx + 1, end_idx):
            dist = _perpendicular_distance_miles(coords[i], start_pt, end_pt)
            if dist > max_dist:
                max_dist = dist
                max_idx = i

        if max_dist > tolerance_miles and max_idx != -1:
            keep[max_idx] = True
            stack.append((start_idx, max_idx))
            stack.append((max_idx, end_idx))

    return [i for i, flag in enumerate(keep) if flag]


def simplify_rdp(
    coords: Sequence[Coord],
    tolerance_miles: float = 0.1,
    max_points: int = 1500,
) -> list[list[float]]:
    """Simplify a [lng, lat] polyline using Ramer-Douglas-Peucker in miles."""
    if not coords:
        return []
    if len(coords) <= 2:
        return [[float(pt[0]), float(pt[1])] for pt in coords]
    if tolerance_miles <= 0.0:
        raise ValueError(f"tolerance_miles must be positive, got {tolerance_miles}")
    if max_points < 2:
        raise ValueError(f"max_points must be at least 2, got {max_points}")

    tol = float(tolerance_miles)
    indices = _rdp_indices(coords, tol)
    for _ in range(24):
        if len(indices) <= max_points:
            break
        tol *= 2.0
        indices = _rdp_indices(coords, tol)

    return [[float(coords[i][0]), float(coords[i][1])] for i in indices]
