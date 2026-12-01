import json

import math
from django.contrib.admin.views.decorators import staff_member_required
from django.db import transaction
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.template.loader import render_to_string

from .forms import MapSearchForm
from .georef import apply_georeference
from .models import ControlPoint, HistoricalMap

MAX_CONTROL_POINTS = 50


def home(request):
    if request.GET:
        form = MapSearchForm(request.GET)
    else:
        form = MapSearchForm()

    maps = HistoricalMap.objects.all()

    if form.is_valid():
        query = form.cleaned_data.get("query")
        year = form.cleaned_data.get("year")
        lat = form.cleaned_data.get("lat")
        lng = form.cleaned_data.get("lng")

        if query:
            maps = maps.filter(Q(title__icontains=query) | Q(source__icontains=query))

        if year:
            maps = maps.filter(year=year)

        if lat is not None and lng is not None:
            maps = maps.filter(
                south__lte=lat, north__gte=lat, west__lte=lng, east__gte=lng
            )
    elif form.is_bound:
        maps = HistoricalMap.objects.none()

    # If JavaScript submitted the search via fetch(), return only the updated results + errors
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        results_html = render_to_string(
            "catalog/partials/map_results.html",
            {"maps": maps, "form": form},
            request=request,
        )
        errors = [
            str(msg)
            for field_errors in form.errors.values()
            for msg in field_errors
        ]
        return JsonResponse({"html": results_html, "errors": errors})

    return render(request, "catalog/home.html", {"maps": maps, "form": form})

def settings(request):
    return render(request, "catalog/settings.html")


def index(request):
    """View function for home page of site."""

    # Generate total count of Historical Maps
    num_maps = HistoricalMap.objects.count()

    # Count maps based on their georeferenced status
    num_georeferenced = HistoricalMap.objects.filter(is_georeferenced=True).count()
    num_pending = HistoricalMap.objects.filter(is_georeferenced=False).count()

    context = {
        "num_maps": num_maps,
        "num_georeferenced": num_georeferenced,
        "num_pending": num_pending,
    }

    # Render the HTML template with the data in the context variable
    return render(request, "index.html", context=context)


def help_page(request):
    """View function for the Help/Tooltips page."""
    return render(request, "catalog/help.html")


# === MAP VIEWER (public) ===
# Shows every aligned historical map over today's map. ?map=<id> picks which one
# is shown first (the "View on map" links on the homepage use this).
def map_view(request):
    # Only maps the georeference tool has aligned (they have overlay corners)
    maps = HistoricalMap.objects.filter(is_georeferenced=True, corners__isnull=False)
    viewer_maps = [
        {
            "id": m.pk,
            "title": m.title,
            "year": m.year,
            "imageUrl": m.image.url,
            "corners": m.corners,
        }
        for m in maps
    ]

    # Start on the requested map if it's one of them, otherwise the oldest
    ids = [m["id"] for m in viewer_maps]
    try:
        requested = int(request.GET.get("map", ""))
    except ValueError:
        requested = None
    selected = requested if requested in ids else (ids[0] if ids else None)

    # Everything the page script needs, passed safely via json_script
    viewer_data = {
        "maps": viewer_maps,
        "selected": selected,
        "messages": {
            "locating": _("Finding your location…"),
            "located": _("You are here (within about %s m)."),
            "locateError": _("Couldn't get your location:"),
        },
    }
    return render(
        request,
        "catalog/map.html",
        {"viewer_maps": viewer_maps, "selected": selected, "viewer_data": viewer_data},
    )


# === GEOREFERENCE TOOL (staff only) ===
# GET: shows the scan next to a live map so staff can click matching points.
# POST: receives the points as JSON, replaces the map's control points, fits the
# alignment, and answers with the overlay corners and error (or a 400 + message).
@staff_member_required
def georeference(request, pk):
    hmap = get_object_or_404(HistoricalMap, pk=pk)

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
            "failed": _("Could not save:"),
            "remove": _("Remove pair"),
        },
    }
    return render(
        request, "catalog/georeference.html", {"map": hmap, "tool_data": tool_data}
    )


# Turns one posted point into clean floats, rejecting anything off the image or
# off the globe. Raises ValueError with a message the tool can show.
def _clean_point(point, hmap):
    x, y = float(point["x"]), float(point["y"])
    lat, lng = float(point["lat"]), float(point["lng"])
    if not all(math.isfinite(v) for v in (x, y, lat, lng)):
        raise ValueError("Point coordinates must be finite numbers.")
    if not (0 <= x <= hmap.image.width and 0 <= y <= hmap.image.height):
        raise ValueError("A point is outside the scanned image.")
    if not (-90 <= lat <= 90 and -180 <= lng <= 180):
        raise ValueError("A point has an impossible latitude or longitude.")
    return {"x": x, "y": y, "lat": lat, "lng": lng}
