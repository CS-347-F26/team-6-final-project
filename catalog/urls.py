from django.urls import path

from . import views

urlpatterns = [
    # Main interactive map viewer
    path("", views.map_view, name="map"),
    # About page, documentation, and map search
    path("about/", views.home, name="about"),
    # RESTful historical map resource routes
    path("maps/", views.map_list, name="map_list"),
    path("maps/new/", views.map_create, name="map_create"),
    path("maps/<int:pk>/", views.map_detail, name="map_detail"),
    path("maps/<int:pk>/edit/", views.map_update, name="map_update"),
    path("maps/<int:pk>/delete/", views.map_delete, name="map_delete"),
    path("maps/<int:pk>/georeference/", views.georeference, name="georeference"),
    # User preferences and profile management (auth lives under /accounts/)
    path("settings/", views.settings, name="settings"),
    path("profile/", views.profile, name="profile"),
    path("profile/edit/", views.profile_edit, name="profile_edit"),
    path("profile/delete/", views.profile_delete, name="profile_delete"),
    # Star/un-star a map or volume from the map page (kind is "map" or "volume")
    path("favorites/<slug:kind>/<int:pk>/", views.favorite, name="favorite"),
]
