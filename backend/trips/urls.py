from django.urls import path

from .views import analyze, geocode, health

urlpatterns = [
    path("health", health, name="health"),
    path("health/", health, name="health-slash"),
    path("geocode", geocode, name="geocode"),
    path("geocode/", geocode, name="geocode-slash"),
    path("analyze", analyze, name="analyze"),
    path("analyze/", analyze, name="analyze-slash"),
]
