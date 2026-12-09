from rest_framework.decorators import api_view
from rest_framework.response import Response

from .services.analyze import analyze_trip
from .services.geocoding import parse_coordinate_string, suggest_places


@api_view(["GET"])
def health(request):
    """Health check endpoint."""
    return Response({"status": "ok"})


@api_view(["GET"])
def geocode(request):
    """Forward-geocode US autocomplete endpoint: GET /api/geocode?q=...&proximity=lat,lng"""
    query = request.query_params.get("q", "")
    raw_proximity = request.query_params.get("proximity", "").strip()
    proximity = parse_coordinate_string(raw_proximity) if raw_proximity else None

    suggestions = suggest_places(query, proximity=proximity)
    return Response({"results": [item.to_dict() for item in suggestions]})


@api_view(["POST"])
def analyze(request):
    """Analyze 3 route options for weather and load risk: POST /api/analyze."""
    result = analyze_trip(request.data)
    return Response(result)
