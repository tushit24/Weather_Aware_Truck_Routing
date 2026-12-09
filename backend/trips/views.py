from rest_framework.decorators import api_view, throttle_classes
from rest_framework.response import Response

from .services.analyze import analyze_trip
from .services.geocoding import parse_coordinate_string, suggest_places
from .services.heatmap import generate_heatmap
from .throttles import AnalyzeRateThrottle, GeocodeRateThrottle, HeatmapRateThrottle


@api_view(["GET"])
def health(request):
    """Health check endpoint."""
    return Response({"status": "ok"})


@api_view(["GET"])
@throttle_classes([GeocodeRateThrottle])
def geocode(request):
    """Forward-geocode US autocomplete endpoint: GET /api/geocode?q=...&proximity=lat,lng"""
    query = request.query_params.get("q", "")
    raw_proximity = request.query_params.get("proximity", "").strip()
    proximity = parse_coordinate_string(raw_proximity) if raw_proximity else None

    suggestions = suggest_places(query, proximity=proximity)
    return Response({"results": [item.to_dict() for item in suggestions]})


@api_view(["POST"])
@throttle_classes([AnalyzeRateThrottle])
def analyze(request):
    """Analyze 3 route options for weather and load risk: POST /api/analyze."""
    result = analyze_trip(request.data)
    return Response(result)


@api_view(["GET", "POST"])
@throttle_classes([HeatmapRateThrottle])
def heatmap(request):
    """Return 49-hour corridor weather risk heatmap: GET/POST /api/heatmap."""
    if request.method == "GET":
        payload = {
            "origin": request.query_params.get("origin"),
            "destination": request.query_params.get("destination"),
            "route_set_id": request.query_params.get("route_set_id"),
            "departure": request.query_params.get("departure"),
            "load_lb": request.query_params.get("load_lb"),
        }
    else:
        payload = request.data
    result = generate_heatmap(payload)
    return Response(result)
