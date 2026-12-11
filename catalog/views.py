import json
import math

from django.contrib import messages
from django.contrib.auth import logout
from django.contrib.auth.decorators import login_required, permission_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.http import require_GET, require_http_methods

from .autoplace import try_auto_place
from .forms import (
    HistoricalMapEditForm,
    HistoricalMapForm,
    MapSearchForm,
    ProfileForm,
)
from .georef import apply_georeference
from .models import ControlPoint, HistoricalMap, MapVolume

MAX_CONTROL_POINTS = 50
MAPS_PER_PAGE = 12


# Names for the background-map switcher (basemap.js), translated for the page
def _basemap_labels():
    return {
        "streets": _("Streets"),
        "light": _("Light"),
        "dark": _("Dark"),
        "topo": _("Topographic"),
        "satellite": _("Satellite"),
    }


@require_GET
def home(request):
    """Render the About page and user guide."""
    return render(request, "catalog/home.html")


# Builds the catalog's cards from the filtered maps: one per standalone map and
# one per volume (holding whichever of its sheets matched), sorted as asked.
def _catalog_entries(maps, sort):
    map_url = reverse("map")
    entries, by_volume = [], {}
    for m in maps.order_by("pk"):  # pk order keeps a volume's sheets in import order
        if m.volume_id is None:
            placed = bool(m.is_georeferenced and m.corners)
            entries.append(
                {
                    "kind": "single",
                    "map": m,
                    "title": m.title,
                    "year": m.year,
                    "source": m.source,
                    "thumb": m.image.url if m.image else "",
                    "placed": placed,
                    "view_url": f"{map_url}?map={m.pk}" if placed else "",
                }
            )
            continue
        entry = by_volume.get(m.volume_id)
        if entry is None:
            entry = by_volume[m.volume_id] = {
                "kind": "set",
                "volume": m.volume,
                "title": m.volume.title,
                "year": m.volume.year,
                "source": m.volume.source,
                "thumb": m.image.url if m.image else "",
                "placed": False,
                "view_url": "",
                "sheets": [],
            }
            entries.append(entry)
        # "Harrisonburg Sanborn map, sheet 2" -> "sheet 2" (the card already has the title)
        prefix = m.volume.title + ", "
        m.sheet_label = m.title[len(prefix):] if m.title.startswith(prefix) else m.title
        entry["sheets"].append(m)
        if m.is_georeferenced and m.corners and not entry["placed"]:
            entry["placed"] = True
            entry["view_url"] = f"{map_url}?volume={m.volume_id}"

    if sort == "newest":
        entries.sort(key=lambda e: (-e["year"], e["title"].lower()))
    elif sort == "title":
        entries.sort(key=lambda e: (e["title"].lower(), e["year"]))
    else:
        entries.sort(key=lambda e: (e["year"], e["title"].lower()))
    for entry in entries:
        entry["decade"] = entry["year"] // 10 * 10
    return entries


@require_GET
def map_list(request):
    """Filter, group, sort, paginate (12 per page), and render the maps catalog.

    Sheets that belong to a volume (like a year of Sanborn maps) are shown as one
    "map set" card instead of one card per sheet; other maps get a card each.
    """
    # Only bind the form data if any search filter was provided.
    search_keys = {"query", "year", "lat", "lng", "sort", "kind"}
    if any(k in request.GET for k in search_keys):
        form = MapSearchForm(request.GET)
    else:
        form = MapSearchForm()

    maps = HistoricalMap.objects.select_related("volume")
    sort = ""

    if form.is_valid():
        query = form.cleaned_data.get("query")
        year = form.cleaned_data.get("year")
        lat = form.cleaned_data.get("lat")
        lng = form.cleaned_data.get("lng")
        kind = form.cleaned_data.get("kind")
        sort = form.cleaned_data.get("sort") or ""

        # Filter by name/location text in the title or source
        if query:
            maps = maps.filter(Q(title__icontains=query) | Q(source__icontains=query))

        # Filter by exact year
        if year:
            maps = maps.filter(year=year)

        # Filter by coordinates (is the point inside the map's bounding box?)
        if lat is not None and lng is not None:
            maps = maps.filter(
                south__lte=lat, north__gte=lat, west__lte=lng, east__gte=lng
            )

        # Only map sets, or only maps that stand on their own
        if kind == "sets":
            maps = maps.filter(volume__isnull=False)
        elif kind == "single":
            maps = maps.filter(volume__isnull=True)
    elif form.is_bound:
        maps = HistoricalMap.objects.none()

    entries = _catalog_entries(maps, sort)
    paginator = Paginator(entries, MAPS_PER_PAGE)
    page_obj = paginator.get_page(request.GET.get("page"))
    page_range = list(
        paginator.get_elided_page_range(page_obj.number, on_each_side=2, on_ends=1)
    )
    # "Place on map" links for the maps this visitor may place
    for entry in page_obj:
        entry["can_place"] = entry["kind"] == "single" and entry["map"].can_be_placed_by(
            request.user
        )
    query_params = request.GET.copy()
    query_params.pop("page", None)

    context = {
        "maps": page_obj,
        "page_obj": page_obj,
        "page_range": page_range,
        "ellipsis": paginator.ELLIPSIS,
        "is_paginated": page_obj.has_other_pages(),
        "querystring": query_params.urlencode(),
        "form": form,
        # Decade headings only make sense when the list is in date order
        "group_by_decade": sort != "title",
    }

    # Return only the updated map list + validation errors for dynamic fetch() searches
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        results_html = render_to_string(
            "catalog/partials/map_results.html",
            context,
            request=request,
        )
        errors = [
            str(msg)
            for field_errors in form.errors.values()
            for msg in field_errors
        ]
        invalid_fields = [field for field in form.errors if field != "__all__"]
        return JsonResponse(
            {
                "html": results_html,
                "errors": errors,
                "invalid_fields": invalid_fields,
            }
        )

    return render(request, "catalog/map_list.html", context)


# === ADD A MAP (map makers and admins) ===
# Map makers are users in the "Map makers" group (see migration 0013), which
# grants catalog.add_historicalmap. Signed-out visitors are sent to log in;
# signed-in users without the role get 403.
@login_required
@permission_required("catalog.add_historicalmap", raise_exception=True)
@require_http_methods(["GET", "POST"])
def map_create(request):
    form = HistoricalMapForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        form.instance.added_by = request.user  # lets them place it with the tool
        hmap = form.save()
        # Same as the admin: try to place the new map from its own coordinates
        try:
            result = try_auto_place(hmap)
        except (OSError, ValueError):
            result = "manual"
        if result == "placed":
            messages.success(
                request, _("“%s” was added and placed on the map automatically.") % hmap
            )
            return redirect(hmap)
        # Not placed automatically: go straight to the tool to place it by hand
        if hmap.can_be_placed_by(request.user):
            messages.success(
                request,
                _(
                    "“%s” was added. Now place it: match at least 3 spots on the "
                    "scan with the same spots on today's map."
                )
                % hmap,
            )
            return redirect("georeference", pk=hmap.pk)
        messages.success(
            request,
            _("“%s” was added. It will appear on the map once it has been placed.")
            % hmap,
        )
        return redirect(hmap)
    return render(request, "catalog/map_form.html", {"form": form})


# Edit a map's details (map makers and admins). The image stays as it is.
@login_required
@permission_required("catalog.change_historicalmap", raise_exception=True)
@require_http_methods(["GET", "POST"])
def map_update(request, pk):
    hmap = get_object_or_404(HistoricalMap, pk=pk)
    form = HistoricalMapEditForm(request.POST or None, instance=hmap)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, _("“%s” was updated.") % hmap)
        return redirect(hmap)
    return render(request, "catalog/map_form.html", {"form": form, "map": hmap})


# Permanently delete a map (GET asks, POST deletes). Its control points go with
# it, and it disappears from everyone's favorites.
@login_required
@permission_required("catalog.delete_historicalmap", raise_exception=True)
@require_http_methods(["GET", "POST"])
def map_delete(request, pk):
    hmap = get_object_or_404(HistoricalMap, pk=pk)
    if request.method == "POST":
        name = str(hmap)
        hmap.delete()
        messages.success(request, _("“%s” was deleted.") % name)
        return redirect("map_list")
    return render(request, "catalog/map_confirm_delete.html", {"map": hmap})


@require_GET
def map_detail(request, pk):
    """Render metadata, alignment status, and viewer links for a single map."""
    hmap = get_object_or_404(HistoricalMap.objects.select_related("volume"), pk=pk)
    # can_place: show the "Place on map" button (admins, or the map maker who added it)
    context = {"map": hmap, "can_place": hmap.can_be_placed_by(request.user)}
    # Signed-in visitors get a favorite star: is this map already saved?
    if request.user.is_authenticated:
        context["map_is_favorite"] = request.user.favorite_maps.filter(pk=hmap.pk).exists()
    return render(request, "catalog/map_detail.html", context)


@require_GET
def settings(request):
    return render(request, "catalog/settings.html")


# Reads a whole-number query parameter, or None if it's missing or not a number
def _int_param(request, name):
    try:
        return int(request.GET.get(name, ""))
    except ValueError:
        return None


# === MAP VIEWER (public) ===
# The main page. Today's map plus a button for each aligned historical map in view.
# Sheets that belong to a volume (like a year of Sanborn maps) share one button
# that lays them all down together. ?map=<id> or ?volume=<id> picks what is shown
# first (the About page's "View on map" links use ?map=).
@require_GET
def map_view(request):
    # Only maps that have been aligned (they have overlay corners)
    maps = HistoricalMap.objects.filter(
        is_georeferenced=True, corners__isnull=False
    ).select_related("volume")

    def sheet(m):
        return {"imageUrl": m.image.url, "corners": m.corners}

    # One entry per button: a standalone map, or a volume with all its sheets
    entries, by_volume = [], {}
    for m in maps:
        if m.volume is None:
            entries.append(
                {
                    "key": f"map-{m.pk}",
                    "title": m.title,
                    "year": m.year,
                    "credit": "",
                    "sheets": [sheet(m)],
                }
            )
        elif m.volume_id in by_volume:
            by_volume[m.volume_id]["sheets"].append(sheet(m))
        else:
            by_volume[m.volume_id] = {
                "key": f"volume-{m.volume_id}",
                "title": m.volume.title,
                "year": m.volume.year,
                "credit": m.volume.credit,
                "sheets": [sheet(m)],
            }
    entries = sorted(
        entries + list(by_volume.values()), key=lambda e: (e["year"], e["title"])
    )

    # Start on the requested map or volume if it's offered; otherwise nothing is
    # picked yet and the page zooms out to show every button
    keys = {e["key"] for e in entries}
    requested_map = _int_param(request, "map")
    requested_volume = _int_param(request, "volume")
    # A link to one sheet of a volume opens the whole volume
    sheet_volumes = {m.pk: m.volume_id for m in maps if m.volume_id}
    if requested_map in sheet_volumes:
        requested_map, requested_volume = None, sheet_volumes[requested_map]
    selected = requested_map if f"map-{requested_map}" in keys else None
    selected_volume = requested_volume if f"volume-{requested_volume}" in keys else None
    if selected is not None:
        selected_key = f"map-{selected}"
    elif selected_volume is not None:
        selected_key = f"volume-{selected_volume}"
    else:
        selected_key = None

    # Everything the page script needs, passed safely via json_script
    viewer_data = {
        "maps": entries,
        "selected": selected_key,
        "messages": {
            "locating": _("Finding your location…"),
            "located": _("You are here (within about %s m)."),
            "locateError": _("Couldn't get your location:"),
            "noneHere": _("No historical maps cover this area."),
            "showAll": _("Show all maps"),
            "inView": _("On this part of the map"),
            "elsewhere": _("Other places"),
            "sheets": _("%s sheets"),
            "single": _("Single map"),
            "decade": _("%ss"),
            "noMatch": _("No maps match your filter."),
            "basemaps": _basemap_labels(),
        },
    }
    # For the title card: how many maps, and the years they span
    years = [e["year"] for e in entries]
    viewer_stats = (
        {"count": len(entries), "first": min(years), "last": max(years)} if entries else None
    )
    return render(
        request,
        "catalog/map.html",
        {
            "viewer_maps": entries,
            "selected": selected,
            "selected_volume": selected_volume,
            "viewer_data": viewer_data,
            "viewer_stats": viewer_stats,
        },
    )


# === GEOREFERENCE TOOL (admins, and map makers for the maps they added) ===
# A page of the main app that isn't in the navigation: it's reached from a map's
# details page, its card in the catalog, the admin, or right after uploading.
# GET: shows the scan next to a live map so the user can click matching points.
# POST: receives the points as JSON, replaces the map's control points, fits the
# alignment, and answers with the overlay corners and error (or a 400 + message).
@login_required
@require_http_methods(["GET", "POST"])
def georeference(request, pk):
    hmap = get_object_or_404(HistoricalMap, pk=pk)
    if not hmap.can_be_placed_by(request.user):
        raise PermissionDenied

    if request.method == "POST":
        # Parse and check every point before touching the database
        try:
            payload = json.loads(request.body)
            if not isinstance(payload, dict) or not isinstance(
                payload.get("points"), list
            ):
                return JsonResponse(
                    {"error": "Expected a JSON object with a 'points' list."},
                    status=400,
                )
            raw_points = payload["points"]
            if not (3 <= len(raw_points) <= MAX_CONTROL_POINTS):
                return JsonResponse(
                    {
                        "error": f"Provide between 3 and {MAX_CONTROL_POINTS} control points."
                    },
                    status=400,
                )
            points = [_clean_point(p, hmap) for p in raw_points]
        except json.JSONDecodeError:
            return JsonResponse({"error": "Invalid JSON payload."}, status=400)
        except (KeyError, TypeError):
            return JsonResponse(
                {"error": "Each point must include numeric x, y, lat, and lng fields."},
                status=400,
            )
        except ValueError as error:
            return JsonResponse({"error": str(error)}, status=400)

        # All-or-nothing: if the fit fails, the old points are kept
        try:
            with transaction.atomic():
                hmap.control_points.all().delete()
                ControlPoint.objects.bulk_create(
                    ControlPoint(map=hmap, **point) for point in points
                )
                apply_georeference(hmap)
        except ValueError as error:
            return JsonResponse({"error": str(error)}, status=400)

        return JsonResponse({"corners": hmap.corners, "rms_error": hmap.rms_error})

    # Everything the page's JavaScript needs, passed safely via json_script
    tool_data = {
        "imageUrl": hmap.image.url,
        "width": hmap.image.width,
        "height": hmap.image.height,
        "corners": hmap.corners,
        "points": list(hmap.control_points.values("x", "y", "lat", "lng")),
        "saveUrl": reverse("georeference", args=[hmap.pk]),
        # Script status messages, translated here so json_script escapes them
        "messages": {
            "pickScan": _("Click a spot on the scanned map."),
            "pickWorld": _("Now click the same spot on today's map."),
            "needMore": _("Add at least 3 pairs to fit the map."),
            "ready": _("Ready to fit. Press Fit & save."),
            "saving": _("Fitting…"),
            "saved": _("Saved. Average error: ± %s m"),
            "savedNoError": _(
                "Saved. Add a 4th pair to measure how accurate the fit is."
            ),
            # How good an average error is (see the guide on the page)
            "qualityGood": _("Excellent fit."),
            "qualityOk": _("Good fit for an old map."),
            "qualityCheck": _("Check your pairs: one may be off."),
            "qualityBad": _("Likely a wrong pair: remove the worst one and fit again."),
            "cancelled": _("Pair cancelled."),
            "failed": _("Could not save:"),
            "remove": _("Remove pair"),
            "basemaps": _basemap_labels(),
        },
    }
    context = {
        "map": hmap,
        "tool_data": tool_data,
        "detail_url": hmap.get_absolute_url(),
        "view_url": reverse("map") + f"?map={hmap.pk}",
    }
    return render(request, "catalog/georeference.html", context)


# Turns one posted point into clean floats, rejecting anything far off the image
# or off the globe. Raises ValueError with a message the tool can show.
# A point may sit a little outside the image: imported Sanborn sheets are cropped
# to their map outline, and some of mapsnap's points fall in the trimmed margin.
# Those points are still correct, so anything within one image-size of the edges
# is accepted; only clearly bogus positions are refused.
def _clean_point(point, hmap):
    x, y = float(point["x"]), float(point["y"])
    lat, lng = float(point["lat"]), float(point["lng"])
    if not all(math.isfinite(v) for v in (x, y, lat, lng)):
        raise ValueError("Point coordinates must be finite numbers.")
    width, height = hmap.image.width, hmap.image.height
    if not (-width <= x <= 2 * width and -height <= y <= 2 * height):
        raise ValueError("A point is far outside the scanned image.")
    if not (-90 <= lat <= 90 and -180 <= lng <= 180):
        raise ValueError("A point has an impossible latitude or longitude.")
    return {"x": x, "y": y, "lat": lat, "lng": lng}


# === USER PROFILE ===
# The signed-in user's own page: their details and favorite maps.
@login_required
@require_GET
def profile(request):
    map_url = reverse("map")
    favorites = [
        {"label": str(m), "year": m.year, "url": f"{map_url}?map={m.pk}"}
        for m in request.user.favorite_maps.all()
    ] + [
        {"label": str(v), "year": v.year, "url": f"{map_url}?volume={v.pk}"}
        for v in request.user.favorite_volumes.all()
    ]
    favorites.sort(key=lambda f: (f["year"], f["label"]))
    return render(request, "catalog/profile.html", {"favorites": favorites})


# Star or un-star a map or volume (the favorite buttons on a map's details page).
# POST {"favorite": true|false}; answers {"favorite": <new state>}.
@require_http_methods(["POST"])
def favorite(request, kind, pk):
    if not request.user.is_authenticated:
        return JsonResponse({"error": "Sign in to save favorites."}, status=403)
    if kind == "map":
        item, favorites = get_object_or_404(HistoricalMap, pk=pk), request.user.favorite_maps
    elif kind == "volume":
        item, favorites = get_object_or_404(MapVolume, pk=pk), request.user.favorite_volumes
    else:
        return JsonResponse({"error": "Unknown kind."}, status=404)
    try:
        wanted = json.loads(request.body)["favorite"]
    except (json.JSONDecodeError, KeyError, TypeError):
        return JsonResponse({"error": "Expected {\"favorite\": true|false}."}, status=400)
    if not isinstance(wanted, bool):
        return JsonResponse({"error": "'favorite' must be true or false."}, status=400)
    if wanted:
        favorites.add(item)
    else:
        favorites.remove(item)
    return JsonResponse({"favorite": wanted})


# Edit first/last name and upload (or clear) a profile picture
@login_required
@require_http_methods(["GET", "POST"])
def profile_edit(request):
    form = ProfileForm(request.POST or None, request.FILES or None, instance=request.user)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, _("Your profile was updated."))
        return redirect("profile")
    return render(request, "catalog/profile_edit.html", {"form": form})


# Permanently delete the signed-in user's account (GET asks, POST deletes)
@login_required
@require_http_methods(["GET", "POST"])
def profile_delete(request):
    if request.method == "POST":
        user = request.user
        logout(request)
        user.delete()
        messages.success(request, _("Your account was deleted."))
        return redirect("map")
    return render(request, "catalog/profile_delete.html")
