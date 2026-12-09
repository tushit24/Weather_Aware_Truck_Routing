from django.urls import path

from .views import analyze, geocode, health, heatmap

urlpatterns = [
    path("health", health, name="health"),
    path("health/", health, name="health-slash"),
    path("geocode", geocode, name="geocode"),
    path("geocode/", geocode, name="geocode-slash"),
    path("analyze", analyze, name="analyze"),
    path("analyze/", analyze, name="analyze-slash"),
    path("heatmap", heatmap, name="heatmap"),
    path("heatmap/", heatmap, name="heatmap-slash"),
]
