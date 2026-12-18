import importlib
import io
import json
import math
import shutil
import tempfile
import urllib.error
from unittest import mock
from urllib.parse import parse_qs, urlparse

from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount
from django.conf import settings as django_settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.urls import resolve, reverse
from PIL import Image, TiffImagePlugin

from . import geotiff, iiif_import, views
from .autoplace import try_auto_place
from .forms import MapSearchForm, ProfileForm
from .georef import apply_georeference, fit_affine, fit_helmert
from .models import ControlPoint, HistoricalMap, MapVolume


# A known rotated + scaled transform (pixel -> lat, lng) used to fake control points
def _true_latlng(x, y):
    return (38.46 + 2e-6 * x - 1.1e-5 * y, -78.88 + 1.3e-5 * x + 3e-6 * y)


# A new, unaligned map that reuses the real Harrisonburg scan (452 x 768 px).
# Tests use this because migration 0005 already aligns the seeded Harrisonburg map.
def _blank_map(title="Test map"):
    return HistoricalMap.objects.create(
        title=title,
        year=1877,
        image="historical_maps/HarrisonburgMap_6dzXitZ.jpg",
    )


# Checks the affine fit recovers a known transform and rejects bad input
class FitAffineTests(SimpleTestCase):
    def test_recovers_known_transform(self):
        points = [
            (x, y, *_true_latlng(x, y))
            for x, y in [(10, 20), (400, 50), (60, 700), (300, 500)]
        ]
        to_latlng = fit_affine(points)
        # Check a spot that wasn't one of the control points
        for got, want in zip(to_latlng(452, 768), _true_latlng(452, 768)):
            self.assertAlmostEqual(got, want, places=9)

    def test_needs_three_points(self):
        with self.assertRaises(ValueError):
            fit_affine([(0, 0, 38.4, -78.8), (10, 10, 38.5, -78.9)])

    def test_rejects_points_in_a_line(self):
        with self.assertRaises(ValueError):
            fit_affine(
                [(0, 0, 38.4, -78.8), (10, 10, 38.5, -78.9), (20, 20, 38.6, -79.0)]
            )


# Checks apply_georeference stores corners, bounds, and error on the map
class ApplyGeoreferenceTests(TestCase):
    def setUp(self):
        self.hmap = _blank_map()

    # Adds perfect control points generated from the known transform
    def add_points(self, pixels):
        for x, y in pixels:
            lat, lng = _true_latlng(x, y)
            ControlPoint.objects.create(map=self.hmap, x=x, y=y, lat=lat, lng=lng)

    def test_stores_corners_bounds_and_error(self):
        self.add_points([(10, 20), (400, 50), (60, 700), (300, 500)])
        apply_georeference(self.hmap)
        self.hmap.refresh_from_db()

        self.assertTrue(self.hmap.is_georeferenced)
        for got, want in zip(self.hmap.corners["topleft"], _true_latlng(0, 0)):
            self.assertAlmostEqual(got, want, places=9)
        # Bounding box covers the rotated image; error is ~0 for perfect points
        self.assertGreater(self.hmap.north, self.hmap.south)
        self.assertGreater(self.hmap.east, self.hmap.west)
        self.assertLess(self.hmap.rms_error, 0.01)

    # 3 points always fit exactly, so no error is reported (None = unknown)
    def test_three_points_have_no_error_value(self):
        self.add_points([(10, 20), (400, 50), (60, 700)])
        apply_georeference(self.hmap)
        self.hmap.refresh_from_db()
        self.assertIsNone(self.hmap.rms_error)


# Checks the custom middleware logs each request with method, path, and status
class RequestLoggingMiddlewareTests(TestCase):
    def test_request_is_logged(self):
        with self.assertLogs("catalog", level="INFO") as logs:
            self.client.get("/")
        # Columns: method, status, time, path
        self.assertRegex(logs.output[0], r"GET\s+200\s+\d+ms\s+/\s")

    # Static file requests should not be logged at all
    def test_static_request_is_skipped(self):
        with self.assertNoLogs("catalog", level="INFO"):
            self.client.get("/static/missing.css")


class HomePageTests(TestCase):
    def test_homepage_loads(self):
        response = self.client.get("/about/")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "History, right where you are.")
        self.assertContains(response, 'href="/maps/"')
        self.assertContains(response, 'href="/settings/"')
        self.assertNotContains(response, 'class="search-form"')
        self.assertNotContains(response, ">Explore maps</a>")

    def test_settings_page_loads(self):
        response = self.client.get("/settings/")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Settings")
        self.assertContains(response, "Language")
        self.assertContains(response, 'action="/i18n/setlang/"')

    def test_settings_page_has_light_dark_mode_toggle(self):
        response = self.client.get("/settings/")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Appearance")
        self.assertContains(response, 'id="theme-toggle"')
        self.assertContains(response, 'role="switch"')
        self.assertContains(response, "catalog/js/theme.js")
        self.assertContains(response, 'localStorage.getItem("theme")')

    def test_selecting_spanish_translates_settings_and_homepage(self):
        # The maps page only shows the empty-state text when there are no maps
        HistoricalMap.objects.all().delete()
        response = self.client.post(
            "/i18n/setlang/",
            {"language": "es", "next": "/settings/"},
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Idioma")
        self.assertContains(response, "Guardar idioma")
        self.assertContains(response, "Más preferencias próximamente")
        homepage = self.client.get("/about/")
        self.assertEqual(homepage.status_code, 200)
        self.assertContains(homepage, "Historia, justo donde estás.")
        maps_page = self.client.get("/maps/")
        self.assertEqual(maps_page.status_code, 200)
        self.assertContains(maps_page, "Estamos agregando mapas")

    def test_spanish_translates_pages_and_preserves_brand_name(self):
        user = get_user_model().objects.create_user(
            "lector", "lector@example.com", "a-strong-pass-123"
        )
        self.client.post("/i18n/setlang/", {"language": "es", "next": "/settings/"})

        settings_page = self.client.get("/settings/")
        self.assertContains(settings_page, "Then <span>&amp;</span> There")
        self.assertContains(settings_page, "Apariencia")
        self.assertContains(settings_page, "El modo claro está activo.")

        map_page = self.client.get("/")
        self.assertContains(map_page, "Antes y ahora")
        self.assertContains(map_page, "Opacidad del mapa histórico")
        self.assertContains(map_page, "Mostrar mi ubicación")

        about_page = self.client.get("/about/")
        self.assertContains(about_page, "Descubre cómo eran los lugares conocidos")
        self.assertContains(about_page, "Los mapas antiguos revelan")
        self.assertContains(about_page, "Documentación")
        self.assertContains(about_page, "Ayuda y cómo usar el mapa")

        maps_page = self.client.get("/maps/")
        self.assertContains(maps_page, "Catálogo")
        self.assertContains(maps_page, "Explorar mapas históricos")
        self.assertContains(maps_page, "Buscar por lugar")

        with override_settings(SOCIALACCOUNT_PROVIDERS=TEST_SOCIAL_PROVIDERS):
            login_page = self.client.get(reverse("account_login"))
            self.assertContains(login_page, "O continúa con")
            self.assertContains(login_page, "Continuar con Google")

        self.client.force_login(user)
        profile_page = self.client.get(reverse("profile"))
        self.assertContains(profile_page, "Tu perfil")
        self.assertContains(profile_page, "Mapas favoritos")
        self.assertContains(profile_page, "Cerrar sesión")

    def test_maps_page_shows_empty_state_without_maps(self):
        # Migration 0002 seeds two maps; remove them to see the empty state
        HistoricalMap.objects.all().delete()
        response = self.client.get("/maps/")

        self.assertContains(response, "Maps are being added")

    def test_map_search_fields_have_visible_labels(self):
        response = self.client.get("/maps/")

        self.assertContains(
            response,
            '<form class="search-form" method="GET" action="/maps/" aria-label="Search historical maps">',
        )
        for field_id, label in (
            ("id_query", "Search by place:"),
            ("id_year", "Year:"),
            ("id_lat", "Latitude:"),
            ("id_lng", "Longitude:"),
        ):
            self.assertContains(response, f'<label for="{field_id}">{label}</label>')
            self.assertContains(response, f'id="{field_id}"')

    def test_map_search_field_labels_are_translated(self):
        self.client.post("/i18n/setlang/", {"language": "es", "next": "/"})
        response = self.client.get("/maps/")

        self.assertContains(
            response, '<label for="id_query">Buscar por lugar:</label>'
        )
        self.assertContains(response, '<label for="id_year">Año:</label>')
        self.assertContains(response, '<label for="id_lat">Latitud:</label>')
        self.assertContains(response, '<label for="id_lng">Longitud:</label>')

    # The 68 seeded Sanborn sheets show as 8 "map set" cards, not 68 cards
    def test_maps_page_groups_volume_sheets_into_sets(self):
        response = self.client.get("/maps/", {"kind": "sets"})
        entries = response.context["page_obj"].paginator.object_list
        self.assertEqual(len(entries), MapVolume.objects.count())
        self.assertTrue(all(e["kind"] == "set" for e in entries))
        self.assertEqual(
            sum(len(e["sheets"]) for e in entries),
            HistoricalMap.objects.filter(volume__isnull=False).count(),
        )
        first = entries[0]
        self.assertContains(response, f'href="/?volume={first["volume"].pk}"')
        self.assertContains(response, "Map set")

    def test_maps_page_show_and_sort_choices(self):
        singles = self.client.get("/maps/", {"kind": "single"})
        entries = singles.context["page_obj"].paginator.object_list
        self.assertTrue(entries)
        self.assertTrue(all(e["kind"] == "single" for e in entries))

        years = [e["year"] for e in self.client.get("/maps/").context["page_obj"]]
        self.assertEqual(years, sorted(years))
        newest = [e["year"] for e in self.client.get("/maps/", {"sort": "newest"}).context["page_obj"]]
        self.assertEqual(newest, sorted(newest, reverse=True))
        by_title = self.client.get("/maps/", {"sort": "title"})
        titles = [e["title"].lower() for e in by_title.context["page_obj"]]
        self.assertEqual(titles, sorted(titles))
        # Decade headings only appear in date order
        self.assertFalse(by_title.context["group_by_decade"])
        # An unknown choice is a form error, not a crash
        self.assertEqual(self.client.get("/maps/", {"sort": "bogus"}).status_code, 200)

    def test_maps_page_lists_historical_maps(self):
        HistoricalMap.objects.create(
            title="Downtown Harrisonburg",
            year=1885,
            image="historical_maps/harrisonburg.png",
            north=38.5,
            south=38.4,
            east=-78.8,
            west=-78.9,
        )

        response = self.client.get("/maps/")

        self.assertContains(response, "Downtown Harrisonburg")
        self.assertContains(response, "1885")

    def test_maps_page_has_catalog_search_help_button(self):
        maps_page = self.client.get(reverse("map_list"))
        self.assertContains(maps_page, 'class="catalog-help-button"')
        self.assertContains(maps_page, f'href="{reverse("about")}#search-help"')
        self.assertContains(maps_page, 'aria-label="Catalog search help"')
        self.assertContains(maps_page, 'title="How to Search the Catalog"')

        about_page = self.client.get(reverse("about"))
        self.assertContains(
            about_page, '<h3 id="search-help">How to Search the Catalog</h3>'
        )

        self.client.post("/i18n/setlang/", {"language": "es", "next": "/maps/"})
        maps_page_es = self.client.get(reverse("map_list"))
        self.assertContains(
            maps_page_es, 'aria-label="Ayuda para buscar en el catálogo"'
        )
        self.assertContains(maps_page_es, 'title="Cómo buscar en el catálogo"')


# Checks the seed migrations (the test DB runs every migration):
# 0004 corrected the year, 0005 aligned Harrisonburg, 0006 aligned the 1892 quad,
# 0009 added the 8 Harrisonburg Sanborn volumes
class SeedMapTests(TestCase):
    def setUp(self):
        self.harrisonburg = HistoricalMap.objects.get(title="Harrisonburg Map")
        self.quad = HistoricalMap.objects.get(title="Quadrangle for Harrisonburg, VA")

    def test_seed_maps_are_corrected(self):
        self.assertEqual(self.harrisonburg.year, 1877)

    # 0006: the quad uses the browser-friendly JPEG and is aligned by its 4 corners
    def test_quad_is_aligned_out_of_the_box(self):
        self.assertTrue(self.quad.is_georeferenced)
        self.assertTrue(self.quad.image.name.endswith(".jpg"))
        self.assertEqual(self.quad.control_points.count(), 4)
        # Its corner points fit almost perfectly (the stored error is in meters)
        self.assertLess(self.quad.rms_error, 10)
        self.assertContains(self.client.get("/"), "Quadrangle for Harrisonburg")

    def test_harrisonburg_is_aligned_out_of_the_box(self):
        self.assertTrue(self.harrisonburg.is_georeferenced)
        self.assertEqual(self.harrisonburg.control_points.count(), 3)
        # It shows up on the main map page with no clicking needed
        self.assertContains(self.client.get("/"), "Harrisonburg Map")

    # The corners stored in 0005 and 0006 must match a fresh fit of their points
    # (within ~1 m), using the real image sizes
    def test_seeded_corners_match_seeded_points(self):
        for hmap in (self.harrisonburg, self.quad):
            points = list(hmap.control_points.values_list("x", "y", "lat", "lng"))
            to_latlng = fit_affine(points)
            width, height = hmap.image.width, hmap.image.height
            pixels = {"topleft": (0, 0), "topright": (width, 0), "bottomleft": (0, height)}
            for name, (x, y) in pixels.items():
                for got, want in zip(hmap.corners[name], to_latlng(x, y)):
                    self.assertAlmostEqual(got, want, delta=1e-5)

    # 0009: every copy of the project gets the Sanborn maps from `migrate`, using
    # the committed images (no download needed)
    def test_sanborn_volumes_are_there_out_of_the_box(self):
        volumes = MapVolume.objects.filter(external_id__startswith="sanborn09029_")
        self.assertEqual(volumes.count(), 8)
        self.assertEqual(
            sorted(volumes.values_list("year", flat=True)),
            [1886, 1891, 1897, 1902, 1907, 1912, 1918, 1924],
        )
        sheets = HistoricalMap.objects.filter(volume__in=volumes)
        self.assertEqual(sheets.count(), 68)
        self.assertEqual(sheets.filter(is_georeferenced=True).count(), 68)
        self.assertEqual(volumes.get(year=1907).sheets.count(), 10)
        # The image files are in the repo
        for sheet in sheets:
            self.assertTrue(
                sheet.image.storage.exists(sheet.image.name), sheet.image.name
            )
        # The map page offers each year as one button
        entries = self.client.get("/").context["viewer_data"]["maps"]
        sanborn = [e for e in entries if e["title"] == "Harrisonburg Sanborn map"]
        self.assertEqual(len(sanborn), 8)

    # The corners stored in 0009 must match a fresh fit of each sheet's points
    def test_sanborn_corners_match_their_points(self):
        for hmap in HistoricalMap.objects.filter(volume__isnull=False):
            points = list(hmap.control_points.values_list("x", "y", "lat", "lng"))
            fit = fit_helmert if len(points) == 2 else fit_affine
            to_latlng = fit(points)
            for got, want in zip(hmap.corners["topleft"], to_latlng(0, 0)):
                self.assertAlmostEqual(got, want, delta=1e-5)

    # Running the import afterwards finds the sheets already there and
    # downloads no images
    def test_import_after_seed_skips_existing_sheets(self):
        seeded = HistoricalMap.objects.filter(volume__external_id="sanborn09029_005")
        page = {
            **MAPSNAP_PAGE,
            "items": [
                {**MAPSNAP_PAGE["items"][0], "id": sheet.external_id}
                for sheet in seeded
            ],
        }
        out = io.StringIO()
        with mock.patch.object(iiif_import, "fetch") as fetch:
            fetch.return_value = json.dumps(page).encode()
            call_command("import_mapsnap", "sanborn09029_005", stdout=out, stderr=out)
        self.assertIn("0 imported", out.getvalue())
        self.assertEqual(fetch.call_count, 1)  # only the volume file, no images
        self.assertEqual(seeded.count(), 10)

    # 0016: the Charlottesville Sanborn volumes also come with `migrate` (5 of
    # mapsnap's 7: in 1886 and 1896 the only placed sheet was too uncertain)
    def test_charlottesville_volumes_are_there_out_of_the_box(self):
        volumes = MapVolume.objects.filter(external_id__startswith="sanborn08995_")
        self.assertEqual(
            sorted(volumes.values_list("year", flat=True)),
            [1891, 1902, 1907, 1913, 1920],
        )
        seed = json.loads(
            (django_settings.BASE_DIR / "catalog/seed_data/charlottesville_sanborn.json").read_text(
                encoding="utf-8"
            )
        )
        sheets = HistoricalMap.objects.filter(volume__in=volumes)
        self.assertEqual(sheets.count(), sum(len(v["sheets"]) for v in seed["volumes"]))
        self.assertFalse(sheets.filter(is_georeferenced=False).exists())
        for sheet in sheets:
            self.assertTrue(sheet.image.storage.exists(sheet.image.name), sheet.image.name)
            # Every sheet lands in or near Charlottesville (about 38.03 N, 78.48 W)
            lat, lng = sheet.corners["topleft"]
            self.assertAlmostEqual(lat, 38.03, delta=0.05)
            self.assertAlmostEqual(lng, -78.48, delta=0.05)
        entries = self.client.get("/").context["viewer_data"]["maps"]
        self.assertEqual(
            len([e for e in entries if e["title"] == "Charlottesville Sanborn map"]), 5
        )

    # 0016: the 1984 city street map, placed by hand in the app, comes placed
    def test_city_streets_1984_is_there_out_of_the_box(self):
        hmap = HistoricalMap.objects.get(
            image="historical_maps/harrisonburg_city_streets_1984.jpg"
        )
        self.assertEqual(hmap.year, 1984)
        self.assertTrue(hmap.is_georeferenced)
        self.assertGreaterEqual(hmap.control_points.count(), 3)
        self.assertLess(hmap.rms_error, 15)
        self.assertIsNone(hmap.added_by)  # its maker's account isn't on other computers
        self.assertTrue(hmap.image.storage.exists(hmap.image.name))
        self.assertContains(self.client.get("/"), hmap.title)

    # Running 0016's seed again (e.g. on a database that already has these maps
    # from the import command or an upload) adds nothing twice
    def test_seed_0016_skips_maps_already_there(self):
        from django.apps import apps as django_apps

        migration = importlib.import_module(
            "catalog.migrations.0016_seed_charlottesville_and_city_streets"
        )
        before = (HistoricalMap.objects.count(), MapVolume.objects.count())
        migration.seed(django_apps, None)
        self.assertEqual((HistoricalMap.objects.count(), MapVolume.objects.count()), before)


# The deployed site runs with DEBUG off. Tests do too, so these check that map
# images under /media/ are still served there, safely.
class MediaServingTests(TestCase):
    def test_map_images_are_served_with_debug_off(self):
        self.assertFalse(django_settings.DEBUG)
        hmap = HistoricalMap.objects.filter(volume__isnull=False).first()
        response = self.client.get(hmap.image.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "image/webp")

    def test_media_serving_stays_inside_the_media_folder(self):
        # Refused (400 Bad Request or 404), never served
        self.assertIn(self.client.get("/media/../manage.py").status_code, (400, 404))
        self.assertEqual(self.client.get("/media/historical_maps/").status_code, 404)
        self.assertEqual(self.client.get("/media/nope.png").status_code, 404)


# Checks the georeferencing tool: who can open it, saving, and bad input
class GeoreferenceToolTests(TestCase):
    def setUp(self):
        self.hmap = _blank_map()
        self.url = reverse("georeference", args=[self.hmap.pk])
        User = get_user_model()
        self.staff = User.objects.create_user("staff", password="pw", is_staff=True)
        self.regular = User.objects.create_user("regular", password="pw")

    # Posts points as JSON the same way the page script does
    def post_points(self, points):
        return self.client.post(
            self.url, json.dumps({"points": points}), content_type="application/json"
        )

    # Signed-out visitors are sent to log in; signed-in users without the right are refused
    def test_anonymous_redirected_and_regular_users_refused(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("account_login"), response["Location"])
        self.client.force_login(self.regular)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.post_points([]).status_code, 403)

    def test_staff_sees_the_tool(self):
        self.client.force_login(self.staff)
        response = self.client.get(self.url)
        self.assertContains(response, 'id="scan-map"')
        self.assertContains(response, self.hmap.image.url)
        # A page of the main site (site header, back link to the map), not the admin
        self.assertContains(response, 'class="site-header"')
        self.assertNotContains(response, 'class="breadcrumbs"')
        self.assertContains(response, f'href="{self.hmap.get_absolute_url()}"')
        self.assertContains(response, "Georeferencing guide")
        self.assertContains(response, 'name="robots" content="noindex"')
        # Hidden: not linked from the navigation
        self.assertNotContains(self.client.get("/"), self.url)

    def test_staff_can_save_points(self):
        self.client.force_login(self.staff)
        points = [
            {"x": x, "y": y, "lat": lat, "lng": lng}
            for x, y in [(10, 20), (400, 50), (60, 700)]
            for lat, lng in [_true_latlng(x, y)]
        ]
        response = self.post_points(points)

        self.assertEqual(response.status_code, 200)
        self.assertIn("topleft", response.json()["corners"])
        self.hmap.refresh_from_db()
        self.assertTrue(self.hmap.is_georeferenced)
        self.assertEqual(self.hmap.control_points.count(), 3)

    def test_bad_points_are_rejected_and_old_points_kept(self):
        ControlPoint.objects.create(map=self.hmap, x=1, y=1, lat=38.4, lng=-78.8)
        self.client.force_login(self.staff)

        # Points in a straight line can't be fitted
        line = [{"x": i, "y": i, "lat": 38.4 + i, "lng": -78.8} for i in (0, 10, 20)]
        self.assertEqual(self.post_points(line).status_code, 400)
        # A latitude of 200 is impossible
        bad = [{"x": 1, "y": 1, "lat": 200, "lng": -78.8}] * 3
        self.assertEqual(self.post_points(bad).status_code, 400)

        # A point wildly far off the scan is refused
        far = [
            {"x": 10, "y": 20, "lat": 38.4, "lng": -78.8},
            {"x": 400, "y": 50, "lat": 38.5, "lng": -78.7},
            {"x": 99999, "y": 1, "lat": 38.6, "lng": -78.9},
        ]
        self.assertEqual(self.post_points(far).status_code, 400)

        # The original point survived all the failed saves
        self.assertEqual(self.hmap.control_points.count(), 1)

    # Imported Sanborn sheets are cropped to their outline, so some of their
    # points sit just outside the image. Saving them again must still work.
    def test_points_just_outside_the_scan_are_accepted(self):
        self.client.force_login(self.staff)
        width, height = self.hmap.image.width, self.hmap.image.height
        points = [
            {"x": x, "y": y, "lat": lat, "lng": lng}
            for x, y in [(-30, -10), (width + 40, 50), (60, height + 25)]
            for lat, lng in [_true_latlng(x, y)]
        ]
        self.assertEqual(self.post_points(points).status_code, 200)
        self.assertEqual(self.hmap.control_points.count(), 3)


# Checks the public map viewer (the main page), its nav link, and the homepage "View on map" links
class MapViewerTests(TestCase):
    # Swap the already-aligned seeded Harrisonburg map for a blank one, and mark
    # the 1892 quad unaligned so tests can check unaligned maps are left out
    def setUp(self):
        MapVolume.objects.all().delete()  # the seeded Sanborn volumes and sheets
        HistoricalMap.objects.filter(title="Harrisonburg Map").delete()
        # The hand-placed 1984 street map seeded by 0016
        HistoricalMap.objects.filter(
            image="historical_maps/harrisonburg_city_streets_1984.jpg"
        ).delete()
        HistoricalMap.objects.filter(title="Quadrangle for Harrisonburg, VA").update(
            is_georeferenced=False
        )
        self.hmap = _blank_map()

    # Aligns the test map with perfect synthetic points
    def align_harrisonburg(self):
        for x, y in [(10, 20), (400, 50), (60, 700), (300, 500)]:
            lat, lng = _true_latlng(x, y)
            ControlPoint.objects.create(map=self.hmap, x=x, y=y, lat=lat, lng=lng)
        apply_georeference(self.hmap)

    # The main page still shows today's map when no historical map is aligned
    def test_empty_state_when_nothing_is_aligned(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "No maps are aligned yet")
        self.assertContains(response, 'id="viewer-map"')

    # Maps are picked with buttons (built by map.js), not the old dropdown
    def test_map_buttons_replace_dropdown(self):
        self.align_harrisonburg()
        response = self.client.get("/")
        self.assertContains(response, 'id="map-buttons"')
        self.assertNotContains(response, 'id="map-select"')
        self.assertNotContains(response, "No maps are aligned yet")

    def test_aligned_map_is_offered_and_preselected(self):
        self.align_harrisonburg()
        response = self.client.get(f"/?map={self.hmap.pk}")
        self.assertContains(response, 'id="viewer-map"')
        self.assertContains(response, self.hmap.image.url)
        self.assertEqual(response.context["selected"], self.hmap.pk)
        # The unaligned 1892 quad is not offered
        self.assertNotContains(response, "Quadrangle for Harrisonburg")

    # No (or a bad) ?map= means nothing is preselected; the page shows all maps' buttons
    def test_bad_map_parameter_selects_nothing(self):
        self.align_harrisonburg()
        for bad in ["", "999", "abc", "\u00b2"]:
            response = self.client.get("/", {"map": bad})
            self.assertEqual(response.status_code, 200)
            self.assertIsNone(response.context["selected"])

    def test_nav_and_view_on_map_links(self):
        # "View on map" only appears once a map is aligned
        self.assertNotContains(self.client.get(reverse("map_list")), "View on map")
        self.align_harrisonburg()
        response = self.client.get(reverse("map_list"))
        self.assertContains(response, 'href="/"')
        self.assertContains(response, f'href="/?map={self.hmap.pk}"')

    # The side panel: a title card with how many maps and which years, plus a filter box
    def test_title_card_and_filter(self):
        self.align_harrisonburg()
        response = self.client.get("/")
        self.assertContains(response, 'class="title-card"')
        self.assertContains(response, 'id="map-filter"')
        stats = response.context["viewer_stats"]
        self.assertEqual(stats["count"], len(response.context["viewer_maps"]))
        self.assertEqual(stats["first"], self.hmap.year)
        # The list's section names are passed to the page script
        messages = response.context["viewer_data"]["messages"]
        self.assertIn("elsewhere", messages)
        self.assertIn("decade", messages)

    # With no maps there is nothing to filter or count
    def test_no_filter_or_stats_without_maps(self):
        response = self.client.get("/")
        self.assertIsNone(response.context["viewer_stats"])
        self.assertNotContains(response, 'id="map-filter"')

    # The background-map switcher gets its (translatable) names from the page data
    def test_basemap_names_are_passed_to_the_page(self):
        response = self.client.get("/")
        labels = response.context["viewer_data"]["messages"]["basemaps"]
        self.assertEqual(set(labels), {"streets", "light", "dark", "topo", "satellite"})
        self.assertContains(response, "catalog/js/basemap.js")


# ---------------------------------------------------------------------------
# Automatic placement: Helmert fit, GeoTIFFs, mapsnap/Allmaps import, volumes
# ---------------------------------------------------------------------------

# Uploaded/imported test images go to a throwaway folder, not the real media/
TEST_MEDIA = tempfile.mkdtemp(prefix="test-media-")


def tearDownModule():
    shutil.rmtree(TEST_MEDIA, ignore_errors=True)


# A similarity transform (shift + rotate + scale, no skew) like a mapsnap sheet's
def _helmert_latlng(x, y):
    angle, meters_per_px = math.radians(20), 0.5
    m_per_lng = 111_320 * math.cos(math.radians(38.45))
    east = meters_per_px * (x * math.cos(angle) + y * math.sin(angle))
    north = meters_per_px * (x * math.sin(angle) - y * math.cos(angle))
    return (38.45 + north / 111_320, -78.87 + east / m_per_lng)


# A small TIFF whose tags say: pixel (0, 0) is at 38.5 N, 79.0 W, and each pixel
# is 0.001 degrees (a plain latitude/longitude GeoTIFF)
def _geotiff_bytes(width=200, height=100):
    ifd = TiffImagePlugin.ImageFileDirectory_v2()
    ifd[33550] = (0.001, 0.001, 0.0)
    ifd.tagtype[33550] = 12  # doubles
    ifd[33922] = (0.0, 0.0, 0.0, -79.0, 38.5, 0.0)
    ifd.tagtype[33922] = 12
    # GeoKey directory: header, then ModelType = 2 (lat/lng) and RasterType = 1
    ifd[34735] = (1, 1, 0, 2, 1024, 0, 1, 2, 1025, 0, 1, 1)
    ifd.tagtype[34735] = 3  # shorts
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), "white").save(buffer, "TIFF", tiffinfo=ifd)
    return buffer.getvalue()


def _jpeg_bytes(width, height):
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), "tan").save(buffer, "JPEG")
    return buffer.getvalue()


# Two annotations trimmed from mapsnap's real 1907 Harrisonburg file, resized to a
# 400 x 500 image: a confident 2-point sheet with an outline, and an unsure one
MAPSNAP_PAGE = {
    "id": "https://data.mapsnap.org/runs/v2.0/iiif/loc/sanborn09029_005.main.iiif.json",
    "type": "AnnotationPage",
    "label": "Harrisonburg, Virginia | 1907 | mapsnap generated fit (2026-10-20)",
    "creator": {"type": "Software", "name": "mapsnap"},
    "items": [
        {
            "id": "https://tile.loc.gov/example/09029_1907-0010/georef",
            "type": "Annotation",
            "label": "Harrisonburg, Virginia | 1907 | sanborn09029_005 p10",
            "metadata": [{"label": "confidence", "value": "0.90"}],
            "target": {
                "source": {
                    "id": "https://tile.loc.gov/example/09029_1907-0010/info.json",
                    "type": "ImageService2",
                    "width": 400,
                    "height": 500,
                },
                "selector": {
                    "type": "SvgSelector",
                    "value": '<svg><polygon points="20,10 380,10 380,490 20,490" /></svg>',
                },
            },
            "body": {
                "type": "FeatureCollection",
                "transformation": {"type": "helmert"},
                "features": [
                    {
                        "type": "Feature",
                        "properties": {"resourceCoords": [276.0, 187.0], "type": "gcp"},
                        "geometry": {
                            "type": "Point",
                            "coordinates": [-78.8707467210653, 38.45282295941673],
                        },
                    },
                    {
                        "type": "Feature",
                        "properties": {"resourceCoords": [168.0, 479.0], "type": "gcp"},
                        "geometry": {
                            "type": "Point",
                            "coordinates": [-78.87227311750827, 38.450982044254765],
                        },
                    },
                ],
            },
        },
        {
            "id": "https://tile.loc.gov/example/09029_1907-0008/georef",
            "type": "Annotation",
            "label": "Harrisonburg, Virginia | 1907 | sanborn09029_005 p8",
            "metadata": [{"label": "confidence", "value": "0.22"}],
            "target": {
                "source": {
                    "id": "https://tile.loc.gov/example/09029_1907-0008/info.json",
                    "width": 400,
                    "height": 500,
                }
            },
            "body": {
                "features": [
                    {
                        "properties": {"resourceCoords": [10, 10]},
                        "geometry": {"coordinates": [-78.871, 38.452]},
                    },
                    {
                        "properties": {"resourceCoords": [300, 400]},
                        "geometry": {"coordinates": [-78.869, 38.450]},
                    },
                ]
            },
        },
    ],
}


# Checks the 2-point fit used for most mapsnap sheets
class FitHelmertTests(SimpleTestCase):
    def test_two_points_recover_a_known_transform(self):
        points = [(x, y, *_helmert_latlng(x, y)) for x, y in [(10, 20), (400, 300)]]
        to_latlng = fit_helmert(points)
        for x, y in [(0, 0), (1000, 50), (250, 800)]:
            for got, want in zip(to_latlng(x, y), _helmert_latlng(x, y)):
                self.assertAlmostEqual(got, want, delta=1e-7)  # about 1 cm

    def test_needs_two_separate_points(self):
        with self.assertRaises(ValueError):
            fit_helmert([(1, 1, 38.4, -78.8)])
        with self.assertRaises(ValueError):
            fit_helmert([(1, 1, 38.4, -78.8), (1, 1, 38.5, -78.8)])


class ApplyHelmertTests(TestCase):
    # Exactly 2 points now align a map (Helmert); its error can't be measured
    def test_two_points_align_a_map(self):
        hmap = _blank_map()
        for x, y in [(10, 20), (400, 700)]:
            lat, lng = _helmert_latlng(x, y)
            ControlPoint.objects.create(map=hmap, x=x, y=y, lat=lat, lng=lng)
        apply_georeference(hmap)
        self.assertTrue(hmap.is_georeferenced)
        self.assertIsNone(hmap.rms_error)
        for got, want in zip(hmap.corners["topleft"], _helmert_latlng(0, 0)):
            self.assertAlmostEqual(got, want, delta=1e-7)


# Checks reading the coordinates stored inside GeoTIFF files
class GeoTiffTests(SimpleTestCase):
    def test_reads_a_latitude_longitude_geotiff(self):
        with Image.open(io.BytesIO(_geotiff_bytes())) as image:
            points = geotiff.corner_points(image)
        self.assertEqual(
            [(x, y) for x, y, _, _ in points], [(0, 0), (200, 0), (0, 100), (200, 100)]
        )
        lat, lng = points[3][2:]
        self.assertAlmostEqual(lat, 38.4)  # 100 px * 0.001 degrees south
        self.assertAlmostEqual(lng, -78.8)  # 200 px * 0.001 degrees east

    def test_plain_images_have_no_corner_points(self):
        with Image.open(io.BytesIO(_jpeg_bytes(20, 20))) as image:
            self.assertIsNone(geotiff.corner_points(image))

    # USGS drew its old quads in this projection: projecting a spot and then
    # un-projecting it must give back the same spot
    def test_polyconic_round_trip(self):
        settings = {
            "lat0": 38.0,
            "lng0": -78.75,
            "false_e": 0.0,
            "false_n": 0.0,
            "ellipsoid": geotiff.CLARKE_1866,
        }
        for lat, lng in [(38.5, -79.0), (38.0, -78.5), (45.0, -70.0)]:
            x, y = geotiff._polyconic(lat, lng, **settings)
            got = geotiff._inverse_polyconic(x, y, **settings)
            self.assertAlmostEqual(got[0], lat, places=8)
            self.assertAlmostEqual(got[1], lng, places=8)

    # The real 1892 USGS GeoTIFF in media/: its own stored coordinates put the
    # printed corners (38°00'-38°30' N, 78°30'-79°00' W) within 150 m
    def test_real_1892_quad_lands_on_its_printed_corners(self):
        path = "media/historical_maps/VA_Harrisonburg_189001_1892_125000_geo_q3EPDW0.tif"
        to_latlng = fit_affine(geotiff.corner_points_from_file(path))
        # The corners as found by hand on the 2500 px wide JPEG (migration 0006)
        scale = 4954 / 2500
        printed = [
            (200.5, 162.0, 38.5, -79.0),
            (2294.3, 162.0, 38.5, -78.5),
            (200.8, 2807.3, 38.0, -79.0),
            (2295.0, 2807.3, 38.0, -78.5),
        ]
        for x, y, lat, lng in printed:
            got_lat, got_lng = to_latlng(x * scale, y * scale)
            self.assertLess(abs(got_lat - lat) * 111_320, 150)
            self.assertLess(abs(got_lng - lng) * 87_000, 150)


# Checks "automatic if possible, otherwise the manual tool" for uploaded maps
@override_settings(MEDIA_ROOT=TEST_MEDIA)
class AutoPlaceTests(TestCase):
    def make_map(self, name, content):
        hmap = HistoricalMap(title="Upload", year=1900)
        hmap.image.save(name, ContentFile(content), save=True)
        return hmap

    def test_geotiff_is_placed_and_converted_to_jpeg(self):
        hmap = self.make_map("quad.tif", _geotiff_bytes())
        self.assertEqual(try_auto_place(hmap), "placed")
        hmap.refresh_from_db()
        self.assertTrue(hmap.is_georeferenced)
        self.assertTrue(hmap.image.name.endswith(".jpg"))
        self.assertEqual(hmap.control_points.count(), 4)
        self.assertAlmostEqual(hmap.north, 38.5, places=6)
        self.assertAlmostEqual(hmap.east, -78.8, places=6)

    def test_plain_scan_is_left_for_the_manual_tool(self):
        hmap = self.make_map("scan.jpg", _jpeg_bytes(50, 50))
        self.assertEqual(try_auto_place(hmap), "manual")
        hmap.refresh_from_db()
        self.assertFalse(hmap.is_georeferenced)

    def test_admin_upload_reports_what_happened(self):
        admin_user = get_user_model().objects.create_superuser("boss", password="pw")
        self.client.force_login(admin_user)
        form = {
            "title": "Uploaded quad",
            "year": 1900,
            "source": "",
            "control_points-TOTAL_FORMS": 0,
            "control_points-INITIAL_FORMS": 0,
        }
        url = reverse("admin:catalog_historicalmap_add")
        # The form has no bounding box to fill in; the fit works it out
        add_page = self.client.get(url)
        self.assertNotContains(add_page, 'name="north"')
        tif = ContentFile(_geotiff_bytes(), name="quad.tif")
        response = self.client.post(url, {**form, "image": tif}, follow=True)
        self.assertContains(response, "placed automatically")

        form["title"] = "Uploaded scan"
        jpg = ContentFile(_jpeg_bytes(40, 40), name="scan.jpg")
        response = self.client.post(url, {**form, "image": jpg}, follow=True)
        self.assertContains(response, "Place it by hand")

    # Once a map is saved its image can't be swapped (its points are measured in
    # that image's pixels), but the map can still be deleted
    def test_image_is_locked_after_saving_but_map_can_be_deleted(self):
        admin_user = get_user_model().objects.create_superuser("boss", password="pw")
        self.client.force_login(admin_user)
        hmap = self.make_map("quad.tif", _geotiff_bytes())
        try_auto_place(hmap)
        hmap.refresh_from_db()
        original, corners = hmap.image.name, hmap.corners

        change_url = reverse("admin:catalog_historicalmap_change", args=[hmap.pk])
        page = self.client.get(change_url)
        self.assertNotContains(page, 'type="file"')  # no way to pick a new image

        # Even a hand-made request with a new image leaves the image alone
        form = {
            "title": "Renamed",
            "year": 1900,
            "source": "",
            "is_georeferenced": "on",
            "control_points-TOTAL_FORMS": 4,
            "control_points-INITIAL_FORMS": 4,
            "image": ContentFile(_jpeg_bytes(40, 40), name="other.jpg"),
        }
        for i, point in enumerate(hmap.control_points.all()):
            form.update(
                {
                    f"control_points-{i}-id": point.pk,
                    f"control_points-{i}-map": hmap.pk,
                    f"control_points-{i}-x": point.x,
                    f"control_points-{i}-y": point.y,
                    f"control_points-{i}-lat": point.lat,
                    f"control_points-{i}-lng": point.lng,
                }
            )
        self.client.post(change_url, form, follow=True)
        hmap.refresh_from_db()
        self.assertEqual(hmap.title, "Renamed")  # other fields still edit fine
        self.assertEqual(hmap.image.name, original)
        self.assertEqual(hmap.corners, corners)

        delete_url = reverse("admin:catalog_historicalmap_delete", args=[hmap.pk])
        self.client.post(delete_url, {"post": "yes"}, follow=True)
        self.assertFalse(HistoricalMap.objects.filter(pk=hmap.pk).exists())


# Checks reading mapsnap/Allmaps files and preparing sheet images
class IiifImportTests(SimpleTestCase):
    def test_parses_sheets_points_and_confidence(self):
        info, sheets, problems = iiif_import.parse_page(MAPSNAP_PAGE)
        self.assertEqual(problems, [])
        self.assertEqual(len(sheets), 2)
        sheet = sheets[0]
        self.assertEqual(sheet.service, "https://tile.loc.gov/example/09029_1907-0010")
        self.assertEqual((sheet.width, sheet.height), (400, 500))
        self.assertEqual(sheet.confidence, 0.9)
        self.assertEqual(len(sheet.outline), 4)
        # GeoJSON is (lng, lat); our points are (x, y, lat, lng)
        self.assertEqual(
            sheet.points[0], (276.0, 187.0, 38.45282295941673, -78.8707467210653)
        )
        self.assertEqual(iiif_import.find_year(info["label"]), 1907)
        self.assertEqual(iiif_import.sheet_name("... p12 [1]"), "sheet 12, part 1")

    def test_image_is_cut_to_its_outline(self):
        sheet = iiif_import.parse_page(MAPSNAP_PAGE)[1][0]
        # The server sent a half-size image (200 x 250)
        webp, points = iiif_import.prepare_image(_jpeg_bytes(200, 250), sheet)
        with Image.open(io.BytesIO(webp)) as image:
            # Cropped to the outline (x 10-190, y 5-245 at half size)
            self.assertEqual(image.size, (181, 241))
        # Points are scaled to the download and shifted by the crop
        self.assertEqual(points[0][:2], (276 / 2 - 10, 187 / 2 - 5))

    def test_outside_the_outline_is_see_through(self):
        sheet = iiif_import.parse_page(MAPSNAP_PAGE)[1][0]
        sheet.outline = [(0, 0), (400, 0), (0, 500)]  # a triangle: top-left half
        webp, _ = iiif_import.prepare_image(_jpeg_bytes(400, 500), sheet)
        with Image.open(io.BytesIO(webp)) as image:
            image = image.convert("RGBA")
            self.assertGreater(image.getpixel((20, 20))[3], 200)  # inside: solid
            self.assertEqual(image.getpixel((390, 490))[3], 0)  # outside: clear

    def test_fetch_retries_when_the_connection_drops(self):
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = b"ok"
        opener = mock.Mock(
            side_effect=[urllib.error.URLError("down"), TimeoutError(), response]
        )
        waits = []
        data = iiif_import.fetch("https://x.test/a", opener=opener, sleep=waits.append)
        self.assertEqual(data, b"ok")
        self.assertEqual(waits, [2.0, 4.0])

    def test_fetch_gives_up_on_missing_files_right_away(self):
        error = urllib.error.HTTPError("https://x.test/a", 404, "Not Found", {}, None)
        opener = mock.Mock(side_effect=error)
        with self.assertRaises(urllib.error.HTTPError):
            iiif_import.fetch("https://x.test/a", opener=opener, sleep=lambda s: None)
        self.assertEqual(opener.call_count, 1)


# Checks the import command end to end, with downloads faked
@override_settings(MEDIA_ROOT=TEST_MEDIA)
class ImportCommandTests(TestCase):
    # Start without the seeded Sanborn volumes so each test sees only its own import
    def setUp(self):
        MapVolume.objects.all().delete()

    def fake_fetch(self, url, **kwargs):
        if url.endswith(".json"):
            return json.dumps(MAPSNAP_PAGE).encode()
        return _jpeg_bytes(100, 125)  # a quarter of 400 x 500

    def run_import(self, *args):
        out = io.StringIO()
        with mock.patch.object(iiif_import, "fetch", side_effect=self.fake_fetch):
            call_command(
                "import_mapsnap", "sanborn09029_005", *args, stdout=out, stderr=out
            )
        return out.getvalue()

    def test_imports_confident_sheets_into_a_volume(self):
        self.assertIn("1 imported, 1 skipped", self.run_import())
        volume = MapVolume.objects.get(external_id="sanborn09029_005")
        self.assertEqual(volume.year, 1907)
        self.assertIn("mapsnap", volume.credit)
        sheet = volume.sheets.get()
        self.assertTrue(sheet.is_georeferenced)
        self.assertEqual(sheet.control_points.count(), 2)
        # The sheet lands on downtown Harrisonburg
        self.assertTrue(38.44 < sheet.south < sheet.north < 38.46)
        self.assertTrue(-78.88 < sheet.west < sheet.east < -78.86)
        # Imported sheets ship with the project, so they're saved in the
        # committed folder, not the uploads folder
        self.assertTrue(sheet.image.name.startswith("historical_maps/"))

    def test_running_again_does_not_duplicate(self):
        self.run_import()
        self.assertIn("already imported", self.run_import())
        self.assertEqual(HistoricalMap.objects.filter(volume__isnull=False).count(), 1)

    def test_low_confidence_sheets_can_be_included(self):
        self.run_import("--min-confidence", "0")
        self.assertEqual(MapVolume.objects.get().sheets.count(), 2)

    def test_dry_run_changes_nothing(self):
        self.assertIn("would import", self.run_import("--dry-run"))
        self.assertFalse(MapVolume.objects.exists())

    # The map page offers the whole volume as one button, with its credit
    def test_viewer_shows_the_volume_as_one_entry(self):
        self.run_import("--min-confidence", "0")
        volume = MapVolume.objects.get()
        sheet = volume.sheets.first()
        entries = self.client.get("/").context["viewer_data"]["maps"]
        mine = [e for e in entries if e["key"] == f"volume-{volume.pk}"]
        self.assertEqual(len(mine), 1)
        self.assertEqual(len(mine[0]["sheets"]), 2)
        self.assertIn("mapsnap", mine[0]["credit"])
        # ?volume= and a link to one of its sheets both open the volume
        for query in (f"?volume={volume.pk}", f"?map={sheet.pk}"):
            response = self.client.get("/" + query)
            self.assertEqual(response.context["selected_volume"], volume.pk)
            self.assertEqual(
                response.context["viewer_data"]["selected"], f"volume-{volume.pk}"
            )


# === USER PROFILES ===
class ProfileTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            "walker", "walker@example.com", "a-strong-pass-123"
        )

    def test_nav_shows_log_in_when_signed_out(self):
        page = self.client.get(reverse("about"))
        self.assertContains(page, reverse("account_login"))
        self.assertNotContains(page, reverse("profile"))

    def test_nav_shows_profile_and_log_out_when_signed_in(self):
        self.client.force_login(self.user)
        page = self.client.get(reverse("about"))
        self.assertContains(page, reverse("profile"))
        self.assertContains(page, reverse("account_logout"))

    def test_profile_requires_login(self):
        response = self.client.get(reverse("profile"))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("account_login"), response["Location"])

    def test_edit_profile_name(self):
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("profile_edit"), {"first_name": "Wal", "last_name": "Ker"}
        )
        self.assertRedirects(response, reverse("profile"))
        self.assertContains(self.client.get(reverse("profile")), "Wal Ker")

    def test_upload_avatar(self):
        media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, media, ignore_errors=True)
        buffer = io.BytesIO()
        Image.new("RGB", (20, 20), "green").save(buffer, "PNG")
        upload = ContentFile(buffer.getvalue(), name="me.png")
        self.client.force_login(self.user)
        with override_settings(MEDIA_ROOT=media):
            response = self.client.post(
                reverse("profile_edit"),
                {"first_name": "", "last_name": "", "avatar": upload},
            )
            self.assertRedirects(response, reverse("profile"))
            self.user.refresh_from_db()
            # Under media/uploads/, which the deployed site keeps across deploys
            self.assertTrue(self.user.avatar.name.startswith("uploads/avatars/"))
            self.assertContains(self.client.get(reverse("profile")), self.user.avatar.url)

    def test_avatar_must_be_an_image(self):
        self.client.force_login(self.user)
        upload = ContentFile(b"not an image", name="me.png")
        response = self.client.post(
            reverse("profile_edit"), {"first_name": "", "last_name": "", "avatar": upload}
        )
        self.assertEqual(response.status_code, 200)  # form redisplayed with an error
        self.user.refresh_from_db()
        self.assertFalse(self.user.avatar)

    def test_delete_account(self):
        self.client.force_login(self.user)
        self.client.get(reverse("profile_delete"))  # confirmation page only
        self.assertTrue(get_user_model().objects.filter(pk=self.user.pk).exists())
        self.client.post(reverse("profile_delete"))
        self.assertFalse(get_user_model().objects.filter(pk=self.user.pk).exists())

    def test_login_page_uses_site_layout(self):
        page = self.client.get(reverse("account_login"))
        self.assertContains(page, "Then <span>&amp;</span> There")


# === FAVORITES ===
# The favorite buttons on a map's details page save maps and volumes to the user's profile.
class FavoriteTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            "starry", "starry@example.com", "a-strong-pass-123"
        )
        self.hmap = _blank_map("Favorite Test Map")
        self.volume = MapVolume.objects.create(title="Favorite Test Atlas", year=1901)

    def post(self, kind, pk, favorite):
        return self.client.post(
            reverse("favorite", args=[kind, pk]),
            json.dumps({"favorite": favorite}),
            content_type="application/json",
        )

    def test_signed_out_cannot_favorite(self):
        response = self.post("map", self.hmap.pk, True)
        self.assertEqual(response.status_code, 403)

    def test_get_not_allowed(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("favorite", args=["map", self.hmap.pk]))
        self.assertEqual(response.status_code, 405)

    def test_favorite_and_unfavorite_map(self):
        self.client.force_login(self.user)
        response = self.post("map", self.hmap.pk, True)
        self.assertEqual(response.json(), {"favorite": True})
        self.assertIn(self.hmap, self.user.favorite_maps.all())
        # Saving twice is harmless
        self.post("map", self.hmap.pk, True)
        self.assertEqual(self.user.favorite_maps.count(), 1)
        response = self.post("map", self.hmap.pk, False)
        self.assertEqual(response.json(), {"favorite": False})
        self.assertFalse(self.user.favorite_maps.exists())

    def test_favorite_volume(self):
        self.client.force_login(self.user)
        self.post("volume", self.volume.pk, True)
        self.assertIn(self.volume, self.user.favorite_volumes.all())

    def test_bad_requests(self):
        self.client.force_login(self.user)
        self.assertEqual(self.post("sheet", self.hmap.pk, True).status_code, 404)
        self.assertEqual(self.post("map", 999999, True).status_code, 404)
        self.assertEqual(self.post("map", self.hmap.pk, "yes").status_code, 400)
        response = self.client.post(
            reverse("favorite", args=["map", self.hmap.pk]),
            "not json",
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)

    def test_favorites_listed_on_profile(self):
        self.user.favorite_maps.add(self.hmap)
        self.user.favorite_volumes.add(self.volume)
        self.client.force_login(self.user)
        page = self.client.get(reverse("profile"))
        self.assertContains(page, "Favorite Test Map (1877)")
        self.assertContains(page, f"?map={self.hmap.pk}")
        self.assertContains(page, "Favorite Test Atlas (1901)")
        self.assertContains(page, f"?volume={self.volume.pk}")
        self.assertNotContains(page, "You haven&#x27;t saved any maps yet.")

    def test_detail_page_shows_favorite_star_when_signed_in(self):
        detail = reverse("map_detail", args=[self.hmap.pk])
        map_url = reverse("favorite", args=["map", self.hmap.pk])

        # Signed out: no star
        page = self.client.get(detail)
        self.assertNotContains(page, map_url)
        self.assertNotContains(page, "favorite.js")

        # Signed in, not saved yet: empty star
        self.client.force_login(self.user)
        page = self.client.get(detail)
        self.assertFalse(page.context["map_is_favorite"])
        self.assertContains(page, f'data-url="{map_url}"')
        self.assertContains(page, "☆</button>")
        self.assertContains(page, 'name="csrfmiddlewaretoken"')

        # Saved: filled star
        self.user.favorite_maps.add(self.hmap)
        page = self.client.get(detail)
        self.assertTrue(page.context["map_is_favorite"])
        self.assertContains(page, "★</button>")

    def test_map_page_has_no_favorite_stars(self):
        self.client.force_login(self.user)
        data = self.client.get(reverse("map")).context["viewer_data"]
        self.assertNotIn("signedIn", data)
        self.assertTrue(all("favoriteUrl" not in e for e in data["maps"]))


# === MAP MAKER ROLE ===
# Members of the "Map makers" group (created by a migration) can add maps
# through /maps/new/ without being staff; everyone else can't see or use it.
class MapMakerTests(TestCase):
    def setUp(self):
        from django.contrib.auth.models import Group

        User = get_user_model()
        self.reader = User.objects.create_user(
            "reader", "reader@example.com", "a-strong-pass-123"
        )
        self.maker = User.objects.create_user(
            "maker", "maker@example.com", "a-strong-pass-123"
        )
        self.maker.groups.add(Group.objects.get(name="Map makers"))
        self.media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media, ignore_errors=True)

    def png(self):
        buffer = io.BytesIO()
        Image.new("RGB", (40, 30), "white").save(buffer, "PNG")
        return ContentFile(buffer.getvalue(), name="new-map.png")

    def test_role_exists_and_grants_add_permission(self):
        self.assertFalse(self.maker.is_staff)
        self.assertTrue(self.maker.has_perm("catalog.add_historicalmap"))
        self.assertFalse(self.reader.has_perm("catalog.add_historicalmap"))

    def test_nav_link_only_for_map_makers(self):
        url = reverse("map_create")
        self.assertNotContains(self.client.get(reverse("about")), url)
        self.client.force_login(self.reader)
        self.assertNotContains(self.client.get(reverse("about")), url)
        self.client.force_login(self.maker)
        self.assertContains(self.client.get(reverse("about")), url)

    def test_form_access(self):
        url = reverse("map_create")
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("account_login"), response["Location"])
        self.client.force_login(self.reader)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(
            self.client.post(url, {"title": "Nope", "year": 1900}).status_code, 403
        )
        self.client.force_login(self.maker)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="image"')

    def test_map_maker_adds_a_map(self):
        self.client.force_login(self.maker)
        with override_settings(MEDIA_ROOT=self.media):
            response = self.client.post(
                reverse("map_create"),
                {"title": "Maker Map", "year": 1910, "source": "Archive", "image": self.png()},
            )
        hmap = HistoricalMap.objects.get(title="Maker Map")
        # A plain PNG can't place itself, so the maker goes straight to the tool
        self.assertRedirects(
            response,
            reverse("georeference", args=[hmap.pk]),
            fetch_redirect_response=False,  # the test image is already cleaned up
        )
        self.assertFalse(hmap.is_georeferenced)
        self.assertEqual(hmap.added_by, self.maker)
        # Uploads go to the folder the deployed site keeps across deploys
        self.assertTrue(hmap.image.name.startswith("uploads/historical_maps/"))

    # --- Placing maps with the georeferencing tool ---
    def _maker_map(self, owner):
        hmap = _blank_map()
        hmap.added_by = owner
        hmap.save()
        return hmap

    def test_maker_can_place_only_maps_they_added(self):
        other = get_user_model().objects.create_user("other", password="pw")
        other.groups.add(self.maker.groups.first())
        mine, theirs = self._maker_map(self.maker), self._maker_map(other)
        seeded = HistoricalMap.objects.filter(added_by__isnull=True).first()
        self.client.force_login(self.maker)

        self.assertEqual(self.client.get(reverse("georeference", args=[mine.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse("georeference", args=[theirs.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse("georeference", args=[seeded.pk])).status_code, 403)

        # Saving points works on their own map
        points = [
            {"x": x, "y": y, "lat": lat, "lng": lng}
            for x, y in [(10, 20), (400, 50), (60, 700), (300, 500)]
            for lat, lng in [_true_latlng(x, y)]
        ]
        response = self.client.post(
            reverse("georeference", args=[mine.pk]),
            json.dumps({"points": points}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        mine.refresh_from_db()
        self.assertTrue(mine.is_georeferenced)

        # A reader who happens to have added a map (e.g. lost the role) can't place it
        self.assertFalse(self._maker_map(self.reader).can_be_placed_by(self.reader))

    def test_place_on_map_button_only_for_people_who_may_place(self):
        mine = self._maker_map(self.maker)
        url = reverse("georeference", args=[mine.pk])
        detail = reverse("map_detail", args=[mine.pk])
        self.assertNotContains(self.client.get(detail), url)
        self.client.force_login(self.reader)
        self.assertNotContains(self.client.get(detail), url)
        self.client.force_login(self.maker)
        response = self.client.get(detail)
        self.assertContains(response, url)
        self.assertContains(response, "Place on map")
        # Their map's catalog card links to the tool too
        self.assertContains(self.client.get(reverse("map_list"), {"kind": "single"}), url)

    def test_invalid_form_is_redisplayed(self):
        self.client.force_login(self.maker)
        response = self.client.post(reverse("map_create"), {"title": "", "year": 12})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(HistoricalMap.objects.filter(year=12).exists())

    # --- Edit and delete ---
    def test_role_grants_edit_and_delete(self):
        self.assertTrue(self.maker.has_perm("catalog.change_historicalmap"))
        self.assertTrue(self.maker.has_perm("catalog.delete_historicalmap"))
        self.assertFalse(self.reader.has_perm("catalog.change_historicalmap"))
        self.assertFalse(self.reader.has_perm("catalog.delete_historicalmap"))

    def test_edit_and_delete_buttons_only_for_map_makers(self):
        hmap = _blank_map("Button Map")
        detail = reverse("map_detail", args=[hmap.pk])
        edit, delete = reverse("map_update", args=[hmap.pk]), reverse("map_delete", args=[hmap.pk])
        page = self.client.get(detail)
        self.assertNotContains(page, edit)
        self.assertNotContains(page, delete)
        self.client.force_login(self.reader)
        self.assertNotContains(self.client.get(detail), edit)
        self.client.force_login(self.maker)
        page = self.client.get(detail)
        self.assertContains(page, edit)
        self.assertContains(page, delete)

    def test_edit_and_delete_access(self):
        hmap = _blank_map("Guarded Map")
        for name in ("map_update", "map_delete"):
            url = reverse(name, args=[hmap.pk])
            self.client.logout()
            self.assertEqual(self.client.get(url).status_code, 302)
            self.client.force_login(self.reader)
            self.assertEqual(self.client.get(url).status_code, 403)
            self.assertEqual(self.client.post(url, {"title": "x", "year": 1900}).status_code, 403)
        self.assertTrue(HistoricalMap.objects.filter(pk=hmap.pk, title="Guarded Map").exists())

    def test_map_maker_edits_a_map(self):
        hmap = _blank_map("Old Title")
        old_image = hmap.image.name
        self.client.force_login(self.maker)
        url = reverse("map_update", args=[hmap.pk])
        page = self.client.get(url)
        self.assertContains(page, 'value="Old Title"')
        self.assertNotContains(page, 'name="image"')  # the image can't be swapped
        response = self.client.post(
            url, {"title": "New Title", "year": 1880, "source": "Library", "image": self.png()}
        )
        self.assertRedirects(response, reverse("map_detail", args=[hmap.pk]))
        hmap.refresh_from_db()
        self.assertEqual((hmap.title, hmap.year, hmap.source), ("New Title", 1880, "Library"))
        self.assertEqual(hmap.image.name, old_image)

    def test_edit_rejects_bad_year(self):
        hmap = _blank_map("Steady Map")
        self.client.force_login(self.maker)
        response = self.client.post(
            reverse("map_update", args=[hmap.pk]), {"title": "Steady Map", "year": 12}
        )
        self.assertEqual(response.status_code, 200)
        hmap.refresh_from_db()
        self.assertEqual(hmap.year, 1877)

    def test_map_maker_deletes_a_map(self):
        hmap = _blank_map("Doomed Map")
        ControlPoint.objects.create(map=hmap, x=1, y=1, lat=38.4, lng=-78.8)
        self.reader.favorite_maps.add(hmap)
        self.client.force_login(self.maker)
        url = reverse("map_delete", args=[hmap.pk])
        self.assertContains(self.client.get(url), "Doomed Map")  # asks first
        self.assertTrue(HistoricalMap.objects.filter(pk=hmap.pk).exists())
        response = self.client.post(url)
        self.assertRedirects(response, reverse("map_list"))
        self.assertFalse(HistoricalMap.objects.filter(pk=hmap.pk).exists())
        self.assertFalse(ControlPoint.objects.filter(map_id=hmap.pk).exists())
        self.assertFalse(self.reader.favorite_maps.exists())


# === PROFILE PICTURE CLEANUP ===
# Old pictures are deleted when replaced, cleared, or when the account is deleted.
class AvatarCleanupTests(TestCase):
    def setUp(self):
        self.media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media, ignore_errors=True)
        override = override_settings(MEDIA_ROOT=self.media)
        override.enable()
        self.addCleanup(override.disable)
        self.user = get_user_model().objects.create_user(
            "walker", "walker@example.com", "a-strong-pass-123"
        )
        self.client.force_login(self.user)

    def _png(self, name="me.png"):
        buffer = io.BytesIO()
        Image.new("RGB", (20, 20), "green").save(buffer, "PNG")
        return ContentFile(buffer.getvalue(), name=name)

    def _upload(self, **extra):
        data = {"first_name": "", "last_name": "", **extra}
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse("profile_edit"), data)
        self.user.refresh_from_db()

    def _exists(self, name):
        return self.user.avatar.storage.exists(name)

    def test_replacing_picture_deletes_old_file(self):
        self._upload(avatar=self._png("first.png"))
        first = self.user.avatar.name
        self._upload(avatar=self._png("second.png"))
        self.assertFalse(self._exists(first))
        self.assertTrue(self._exists(self.user.avatar.name))

    def test_clearing_picture_deletes_file(self):
        self._upload(avatar=self._png())
        name = self.user.avatar.name
        self._upload(**{"avatar-clear": "on"})
        self.assertFalse(self.user.avatar)
        self.assertFalse(self._exists(name))

    def test_saving_without_new_picture_keeps_file(self):
        self._upload(avatar=self._png())
        name = self.user.avatar.name
        self._upload(first_name="Wal")
        self.assertEqual(self.user.avatar.name, name)
        self.assertTrue(self._exists(name))

    def test_deleting_account_deletes_file(self):
        self._upload(avatar=self._png())
        name = self.user.avatar.name
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse("profile_delete"))
        self.assertFalse(self._exists(name))


# === FORM & INPUT VALIDATION (I50) ===
class MapSearchFormTests(SimpleTestCase):
    def test_empty_and_valid_inputs_are_valid(self):
        self.assertTrue(MapSearchForm(data={}).is_valid())
        self.assertTrue(
            MapSearchForm(
                data={"query": "Harrisonburg", "year": 1885, "lat": 38.45, "lng": -78.87}
            ).is_valid()
        )

    def test_invalid_year_range_and_type(self):
        for bad_year in (999, 10000):
            form = MapSearchForm(data={"year": bad_year})
            self.assertFalse(form.is_valid())
            self.assertIn("Please enter a valid 4-digit year.", form.errors["year"])

        form_text = MapSearchForm(data={"year": "twenty"})
        self.assertFalse(form_text.is_valid())
        self.assertIn("Year must be a valid integer.", form_text.errors["year"])

    def test_query_max_length(self):
        form = MapSearchForm(data={"query": "a" * 101})
        self.assertFalse(form.is_valid())
        self.assertIn(
            "Search query must be 100 characters or fewer.", form.errors["query"]
        )

    def test_invalid_latitude_bounds_and_non_finite(self):
        for bad_lat in (-90.1, 90.1):
            form = MapSearchForm(data={"lat": bad_lat, "lng": -78.87})
            self.assertFalse(form.is_valid())
            self.assertIn(
                "Latitude must be between -90 and 90 degrees.", form.errors["lat"]
            )

        for non_finite in ("nan", "inf", "-inf"):
            form = MapSearchForm(data={"lat": non_finite, "lng": -78.87})
            self.assertFalse(form.is_valid())
            self.assertIn("Latitude must be a valid number.", form.errors["lat"])

        form_text = MapSearchForm(data={"lat": "north", "lng": -78.87})
        self.assertFalse(form_text.is_valid())
        self.assertIn("Latitude must be a valid number.", form_text.errors["lat"])

    def test_invalid_longitude_bounds_and_non_finite(self):
        for bad_lng in (-180.1, 180.1):
            form = MapSearchForm(data={"lat": 38.45, "lng": bad_lng})
            self.assertFalse(form.is_valid())
            self.assertIn(
                "Longitude must be between -180 and 180 degrees.", form.errors["lng"]
            )

        for non_finite in ("nan", "inf", "-inf"):
            form = MapSearchForm(data={"lat": 38.45, "lng": non_finite})
            self.assertFalse(form.is_valid())
            self.assertIn("Longitude must be a valid number.", form.errors["lng"])

        form_text = MapSearchForm(data={"lat": 38.45, "lng": "west"})
        self.assertFalse(form_text.is_valid())
        self.assertIn("Longitude must be a valid number.", form_text.errors["lng"])

    def test_partial_coordinates_require_both_fields(self):
        for partial in ({"lat": 38.45}, {"lng": -78.87}):
            form = MapSearchForm(data=partial)
            self.assertFalse(form.is_valid())
            self.assertIn(
                "Both latitude and longitude must be provided together.",
                form.non_field_errors(),
            )

    def test_invalid_sibling_coordinate_does_not_duplicate_pair_error(self):
        form = MapSearchForm(data={"lat": 38.45, "lng": "west"})
        self.assertFalse(form.is_valid())
        self.assertIn("lng", form.errors)
        self.assertEqual(list(form.non_field_errors()), [])

    def test_widget_html5_validation_attributes(self):
        form = MapSearchForm()
        self.assertEqual(str(form.fields["year"].widget.attrs["min"]), "1000")
        self.assertEqual(str(form.fields["year"].widget.attrs["max"]), "9999")
        self.assertEqual(str(form.fields["lat"].widget.attrs["min"]), "-90.0")
        self.assertEqual(str(form.fields["lat"].widget.attrs["max"]), "90.0")
        self.assertEqual(str(form.fields["lng"].widget.attrs["min"]), "-180.0")
        self.assertEqual(str(form.fields["lng"].widget.attrs["max"]), "180.0")
        self.assertIn("data-validation-msg", form.fields["year"].widget.attrs)


class MapSearchValidationViewTests(TestCase):
    def test_maps_page_loads_client_validation_hooks(self):
        response = self.client.get(reverse("map_list"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "catalog/js/search_validation.js")
        self.assertContains(response, 'id="map-results"')
        self.assertContains(
            response,
            'data-pair-error="Both latitude and longitude must be provided together."',
        )
        self.assertNotContains(response, 'class="search-errors"')

    def test_invalid_year_shows_error_message_and_hides_results(self):
        response = self.client.get(reverse("map_list"), {"year": "10000"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'class="search-errors"')
        self.assertContains(response, "Please enter a valid 4-digit year.")
        self.assertContains(response, "Invalid search input")
        self.assertNotContains(response, "Harrisonburg Map")

    def test_partial_coordinates_shows_error_message(self):
        response = self.client.get(reverse("map_list"), {"lat": "38.45"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response, "Both latitude and longitude must be provided together."
        )

    def test_invalid_coordinates_show_error_messages(self):
        res_lat = self.client.get(reverse("map_list"), {"lat": "91", "lng": "-78.87"})
        self.assertContains(res_lat, "Latitude must be between -90 and 90 degrees.")

        res_lng = self.client.get(reverse("map_list"), {"lat": "38.45", "lng": "-181"})
        self.assertContains(res_lng, "Longitude must be between -180 and 180 degrees.")

    def test_valid_search_and_no_results_state(self):
        res_hit = self.client.get(
            reverse("map_list"), {"query": "Harrisonburg", "year": "1877"}
        )
        self.assertContains(res_hit, "Harrisonburg Map")
        self.assertNotContains(res_hit, 'class="search-errors"')

        res_miss = self.client.get(reverse("map_list"), {"query": "NoSuchPlace"})
        self.assertContains(res_miss, "No matching maps found")
        self.assertNotContains(res_miss, 'class="search-errors"')

    def test_ajax_search_returns_filtered_partial_and_no_errors(self):
        response = self.client.get(
            reverse("map_list"),
            {"year": "1886"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["errors"], [])
        self.assertEqual(payload["invalid_fields"], [])
        self.assertIn("1886", payload["html"])
        self.assertNotIn("Harrisonburg Map", payload["html"])
        self.assertNotIn("<!doctype html>", payload["html"].lower())

    def test_ajax_invalid_input_returns_errors_and_invalid_fields(self):
        res_year = self.client.get(
            reverse("map_list"),
            {"year": "10000"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(res_year.status_code, 200)
        payload_year = res_year.json()
        self.assertIn("Please enter a valid 4-digit year.", payload_year["errors"])
        self.assertEqual(payload_year["invalid_fields"], ["year"])
        self.assertIn("Invalid search input", payload_year["html"])

        res_pair = self.client.get(
            reverse("map_list"),
            {"lat": "38.45"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        payload_pair = res_pair.json()
        self.assertIn(
            "Both latitude and longitude must be provided together.",
            payload_pair["errors"],
        )
        self.assertEqual(payload_pair["invalid_fields"], [])

    def test_profile_form_rejects_oversized_avatar(self):
        fake_big_image = ContentFile(b"0" * (ProfileForm.MAX_AVATAR_BYTES + 1), name="big.png")
        form = ProfileForm(data={"first_name": "Wal", "last_name": "Ker"})
        form.cleaned_data = {"avatar": fake_big_image}
        with self.assertRaisesMessage(
            Exception, "Profile pictures must be 2 MB or smaller."
        ):
            form.clean_avatar()

    def test_georeference_rejects_non_finite_and_invalid_payloads(self):
        hmap = _blank_map()
        staff = get_user_model().objects.create_user(
            "staffval", password="pw", is_staff=True
        )
        self.client.force_login(staff)
        url = reverse("georeference", args=[hmap.pk])

        res_nan = self.client.post(
            url,
            data=(
                '{"points": ['
                '{"x": 10, "y": 20, "lat": NaN, "lng": -78.8}, '
                '{"x": 40, "y": 50, "lat": 38.5, "lng": -78.7}, '
                '{"x": 60, "y": 70, "lat": 38.6, "lng": -78.9}'
                "]}"
            ),
            content_type="application/json",
        )
        self.assertEqual(res_nan.status_code, 400)
        self.assertIn("finite", res_nan.json()["error"])

        res_few = self.client.post(
            url,
            data=json.dumps({"points": [{"x": 10, "y": 20, "lat": 38.4, "lng": -78.8}]}),
            content_type="application/json",
        )
        self.assertEqual(res_few.status_code, 400)
        self.assertIn("between 3 and 50", res_few.json()["error"])

        res_bad_json = self.client.post(
            url, data="{not json", content_type="application/json"
        )
        self.assertEqual(res_bad_json.status_code, 400)
        self.assertEqual(res_bad_json.json()["error"], "Invalid JSON payload.")

    def test_model_rejects_invalid_bounds_and_year(self):
        bad_bounds = HistoricalMap(
            title="Flipped Bounds",
            year=1900,
            image="historical_maps/HarrisonburgMap_6dzXitZ.jpg",
            north=38.0,
            south=39.0,
            east=-78.0,
            west=-79.0,
        )
        with self.assertRaises(ValidationError):
            bad_bounds.full_clean()
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                bad_bounds.save()

        bad_year = HistoricalMap(
            title="Bad Year",
            year=999,
            image="historical_maps/HarrisonburgMap_6dzXitZ.jpg",
        )
        with self.assertRaises(ValidationError):
            bad_year.full_clean()
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                bad_year.save()


# === URL ROUTING (B80) ===
class UrlRoutingTests(TestCase):
    def setUp(self):
        self.hmap = _blank_map("Routing Test Map")
        self.user = get_user_model().objects.create_user(
            "router", "router@example.com", "a-strong-pass-123"
        )

    def test_named_urls_reverse_and_resolve(self):
        expected = [
            ("map", [], "/", views.map_view),
            ("about", [], "/about/", views.home),
            ("map_list", [], "/maps/", views.map_list),
            ("map_detail", [self.hmap.pk], f"/maps/{self.hmap.pk}/", views.map_detail),
            (
                "georeference",
                [self.hmap.pk],
                f"/maps/{self.hmap.pk}/georeference/",
                views.georeference,
            ),
            ("settings", [], "/settings/", views.settings),
            ("profile", [], "/profile/", views.profile),
            ("profile_edit", [], "/profile/edit/", views.profile_edit),
            ("profile_delete", [], "/profile/delete/", views.profile_delete),
        ]
        for name, args, expected_path, expected_view in expected:
            url = reverse(name, args=args)
            self.assertEqual(url, expected_path)
            self.assertEqual(resolve(url).func, expected_view)

    def test_historical_map_get_absolute_url(self):
        self.assertEqual(self.hmap.get_absolute_url(), f"/maps/{self.hmap.pk}/")

    def test_map_list_and_search(self):
        response = self.client.get(reverse("map_list"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Routing Test Map")
        self.assertContains(response, 'action="/maps/"')

        filtered = self.client.get(reverse("map_list"), {"query": "Routing Test"})
        self.assertContains(filtered, "Routing Test Map")
        self.assertNotContains(filtered, "Harrisonburg Map")

        ajax = self.client.get(
            reverse("map_list"),
            {"query": "Routing Test"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(ajax.status_code, 200)
        self.assertIn("Routing Test Map", ajax.json()["html"])

    def test_map_detail_page_and_404(self):
        response = self.client.get(self.hmap.get_absolute_url())
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Routing Test Map")
        self.assertContains(response, str(self.hmap.year))
        self.assertContains(response, reverse("map_list"))

        missing = self.client.get(reverse("map_detail", args=[999999]))
        self.assertEqual(missing.status_code, 404)

    def test_read_only_routes_reject_post(self):
        self.client.force_login(self.user)
        for url in (
            reverse("map"),
            reverse("about"),
            reverse("map_list"),
            self.hmap.get_absolute_url(),
            reverse("settings"),
            reverse("profile"),
        ):
            self.assertEqual(self.client.post(url).status_code, 405)


# === CSRF PROTECTION & BASIC SECURITY (B190) ===
class CsrfSecurityTests(TestCase):
    def setUp(self):
        self.hmap = _blank_map("Security Test Map")
        User = get_user_model()
        self.user = User.objects.create_user(
            "secuser", "secuser@example.com", "a-strong-pass-123"
        )
        self.staff = User.objects.create_user(
            "secstaff", "secstaff@example.com", "a-strong-pass-123", is_staff=True
        )

    def test_security_middleware_enabled(self):
        self.assertIn(
            "django.middleware.csrf.CsrfViewMiddleware", django_settings.MIDDLEWARE
        )
        self.assertIn(
            "django.middleware.security.SecurityMiddleware", django_settings.MIDDLEWARE
        )
        self.assertIn(
            "django.middleware.clickjacking.XFrameOptionsMiddleware",
            django_settings.MIDDLEWARE,
        )

    def test_security_headers_present(self):
        response = self.client.get(reverse("about"))
        self.assertEqual(response.headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(response.headers.get("X-Frame-Options"), "DENY")

    def test_post_forms_include_csrf_token(self):
        for url in (
            reverse("settings"),
            reverse("account_login"),
            reverse("account_signup"),
        ):
            response = self.client.get(url)
            self.assertContains(response, 'name="csrfmiddlewaretoken"')

        self.client.force_login(self.user)
        for url in (
            reverse("about"),
            reverse("profile_edit"),
            reverse("profile_delete"),
        ):
            response = self.client.get(url)
            self.assertContains(response, 'name="csrfmiddlewaretoken"')

        self.client.force_login(self.staff)
        georef = self.client.get(reverse("georeference", args=[self.hmap.pk]))
        self.assertContains(georef, 'name="csrfmiddlewaretoken"')

    def test_csrf_enforcement_on_post_views(self):
        csrf_client = Client(enforce_csrf_checks=True)

        # Settings language POST without CSRF token is rejected with 403
        blocked_lang = csrf_client.post("/i18n/setlang/", {"language": "es"})
        self.assertEqual(blocked_lang.status_code, 403)

        csrf_client.get(reverse("settings"))
        token = csrf_client.cookies["csrftoken"].value
        ok_lang = csrf_client.post(
            "/i18n/setlang/",
            {"language": "es", "next": "/settings/", "csrfmiddlewaretoken": token},
        )
        self.assertEqual(ok_lang.status_code, 302)

        # Profile edit POST without CSRF token is rejected with 403
        csrf_client.force_login(self.user)
        blocked_edit = csrf_client.post(reverse("profile_edit"), {"first_name": "Sec"})
        self.assertEqual(blocked_edit.status_code, 403)

        csrf_client.get(reverse("profile_edit"))
        token = csrf_client.cookies["csrftoken"].value
        ok_edit = csrf_client.post(
            reverse("profile_edit"),
            {"first_name": "Sec", "last_name": "User", "csrfmiddlewaretoken": token},
        )
        self.assertEqual(ok_edit.status_code, 302)
        self.user.refresh_from_db()
        self.assertEqual(self.user.first_name, "Sec")

        # Profile delete POST without CSRF token is rejected with 403
        blocked_delete = csrf_client.post(reverse("profile_delete"))
        self.assertEqual(blocked_delete.status_code, 403)
        self.assertTrue(get_user_model().objects.filter(pk=self.user.pk).exists())

        csrf_client.get(reverse("profile_delete"))
        token = csrf_client.cookies["csrftoken"].value
        ok_delete = csrf_client.post(
            reverse("profile_delete"), {"csrfmiddlewaretoken": token}
        )
        self.assertEqual(ok_delete.status_code, 302)
        self.assertFalse(get_user_model().objects.filter(pk=self.user.pk).exists())

    def test_csrf_enforcement_on_georeference_ajax_post(self):
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.staff)
        url = reverse("georeference", args=[self.hmap.pk])
        points = [
            {"x": x, "y": y, "lat": lat, "lng": lng}
            for x, y in [(10, 20), (400, 50), (60, 700)]
            for lat, lng in [_true_latlng(x, y)]
        ]
        payload = json.dumps({"points": points})

        blocked = csrf_client.post(url, data=payload, content_type="application/json")
        self.assertEqual(blocked.status_code, 403)

        csrf_client.get(url)
        token = csrf_client.cookies["csrftoken"].value
        allowed = csrf_client.post(
            url,
            data=payload,
            content_type="application/json",
            HTTP_X_CSRFTOKEN=token,
        )
        self.assertEqual(allowed.status_code, 200)
        self.assertIn("corners", allowed.json())


# === MAP CATALOG PAGINATION (I40) ===
class MapPaginationTests(TestCase):
    def setUp(self):
        HistoricalMap.objects.all().delete()

    def _create_maps(self, count, prefix="Town Map", year=1900):
        for i in range(1, count + 1):
            HistoricalMap.objects.create(
                title=f"{prefix} {i:02d}",
                year=year,
                image="historical_maps/HarrisonburgMap_6dzXitZ.jpg",
            )

    def test_twelve_or_fewer_maps_do_not_show_pagination(self):
        self._create_maps(12)
        response = self.client.get(reverse("map_list"))
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["is_paginated"])
        self.assertEqual(len(response.context["page_obj"]), 12)
        self.assertNotContains(response, 'class="pagination"')

    def test_over_twelve_maps_are_paginated(self):
        self._create_maps(15)
        page1 = self.client.get(reverse("map_list"))
        self.assertEqual(page1.status_code, 200)
        self.assertTrue(page1.context["is_paginated"])
        self.assertEqual(len(page1.context["page_obj"]), 12)
        self.assertContains(page1, 'class="pagination"')
        self.assertContains(page1, "Town Map 01")
        self.assertContains(page1, "Town Map 12")
        self.assertNotContains(page1, "Town Map 13")

        page2 = self.client.get(reverse("map_list"), {"page": 2})
        self.assertEqual(page2.status_code, 200)
        self.assertEqual(len(page2.context["page_obj"]), 3)
        self.assertContains(page2, "Town Map 13")
        self.assertContains(page2, "Town Map 15")
        self.assertNotContains(page2, "Town Map 01")

    def test_pagination_preserves_search_filters_and_handles_ajax(self):
        self._create_maps(14, prefix="Valley", year=1910)
        self._create_maps(5, prefix="Coastal", year=1920)

        page1 = self.client.get(reverse("map_list"), {"query": "Valley"})
        self.assertTrue(page1.context["is_paginated"])
        self.assertContains(page1, "query=Valley&amp;page=2")
        self.assertNotContains(page1, "Coastal")

        page2 = self.client.get(
            reverse("map_list"),
            {"query": "Valley", "page": 2},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(page2.status_code, 200)
        html = page2.json()["html"]
        self.assertIn("Valley 13", html)
        self.assertIn("Valley 14", html)
        self.assertNotIn("Valley 01", html)
        self.assertIn("query=Valley&amp;page=1", html)

    def test_invalid_page_number_falls_back_gracefully(self):
        self._create_maps(14)
        bad = self.client.get(reverse("map_list"), {"page": "not-a-number"})
        self.assertEqual(bad.status_code, 200)
        self.assertEqual(bad.context["page_obj"].number, 1)

        too_high = self.client.get(reverse("map_list"), {"page": 999})
        self.assertEqual(too_high.status_code, 200)
        self.assertEqual(too_high.context["page_obj"].number, 2)


# === THIRD-PARTY OAUTH / SOCIAL SIGN IN (S81) ===
TEST_SOCIAL_PROVIDERS = {
    "google": {
        "SCOPE": ["profile", "email"],
        "AUTH_PARAMS": {"access_type": "online"},
        "OAUTH_PKCE_ENABLED": True,
        "APP": {"client_id": "test-google-id", "secret": "test-google-secret", "key": ""},
    },
}


@override_settings(SOCIALACCOUNT_PROVIDERS=TEST_SOCIAL_PROVIDERS)
class SocialAuthTests(TestCase):
    def _fake_session(self, responses_by_url):
        """Return a mock requests.Session whose .get(url) looks up canned JSON."""
        sess = mock.MagicMock()
        sess.__enter__.return_value = sess
        sess.__exit__.return_value = False

        def fake_get(url, **kwargs):
            resp = mock.MagicMock()
            resp.ok = True
            resp.status_code = 200
            resp.json.return_value = responses_by_url[url]
            return resp

        sess.get.side_effect = fake_get
        return sess

    def _run_oauth_flow(self, provider_id, responses_by_url):
        """Start OAuth via POST, extract state, and complete the provider callback."""
        login_url = reverse(f"{provider_id}_login")
        start = self.client.post(login_url)
        self.assertEqual(start.status_code, 302)
        state = parse_qs(urlparse(start["Location"]).query)["state"][0]

        callback_url = reverse(f"{provider_id}_callback")
        with (
            mock.patch(
                "allauth.socialaccount.providers.oauth2.client.OAuth2Client.get_access_token",
                return_value={"access_token": "fake-access-token"},
            ),
            mock.patch(
                "allauth.socialaccount.adapter.DefaultSocialAccountAdapter.get_requests_session",
                return_value=self._fake_session(responses_by_url),
            ),
        ):
            return self.client.get(
                callback_url, {"code": "fake-auth-code", "state": state}
            )

    def test_login_and_signup_pages_render_google_sign_in(self):
        for url_name in ("account_login", "account_signup"):
            page = self.client.get(reverse(url_name))
            self.assertEqual(page.status_code, 200)
            self.assertContains(page, "Or continue with")
            self.assertContains(page, "Continue with Google")
            self.assertContains(page, reverse("google_login"))

    @override_settings(SOCIALACCOUNT_PROVIDERS={"google": {}})
    def test_unconfigured_provider_is_hidden_cleanly(self):
        page = self.client.get(reverse("account_login"))
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, "Or continue with")
        self.assertNotContains(page, "Continue with Google")

    def test_provider_get_renders_confirmation_and_post_redirects_to_oauth(self):
        login_url = reverse("google_login")
        get_resp = self.client.get(login_url)
        self.assertEqual(get_resp.status_code, 200)
        post_resp = self.client.post(login_url)
        self.assertEqual(post_resp.status_code, 302)
        self.assertEqual(urlparse(post_resp["Location"]).netloc, "accounts.google.com")

    def test_google_registration_and_repeat_sign_in(self):
        google_userinfo = {
            "https://www.googleapis.com/oauth2/v2/userinfo": {
                "id": "google-uid-101",
                "email": "ada@example.com",
                "verified_email": True,
                "given_name": "Ada",
                "family_name": "Lovelace",
                "name": "Ada Lovelace",
            }
        }
        response = self._run_oauth_flow("google", google_userinfo)
        self.assertRedirects(response, "/")

        User = get_user_model()
        user = User.objects.get(email="ada@example.com")
        self.assertEqual(user.first_name, "Ada")
        self.assertEqual(user.last_name, "Lovelace")
        self.assertTrue(
            EmailAddress.objects.filter(
                user=user, email="ada@example.com", verified=True
            ).exists()
        )
        self.assertTrue(
            SocialAccount.objects.filter(
                user=user, provider="google", uid="google-uid-101"
            ).exists()
        )

        # Profile shows connected Google provider and "Set password" (no usable password yet)
        profile_page = self.client.get(reverse("profile"))
        self.assertContains(profile_page, "Google")
        self.assertContains(profile_page, reverse("socialaccount_connections"))
        self.assertContains(profile_page, reverse("account_set_password"))

        # Log out and sign in again with Google -> reuses same user, no duplicate
        self.client.post(reverse("account_logout"))
        repeat_resp = self._run_oauth_flow("google", google_userinfo)
        self.assertRedirects(repeat_resp, "/")
        self.assertEqual(User.objects.filter(email="ada@example.com").count(), 1)

    def test_verified_social_login_auto_connects_existing_local_user(self):
        user = get_user_model().objects.create_user(
            "localwalker", "shared@example.com", "a-strong-pass-123"
        )
        EmailAddress.objects.create(
            user=user, email="shared@example.com", verified=True, primary=True
        )

        google_userinfo = {
            "https://www.googleapis.com/oauth2/v2/userinfo": {
                "id": "google-uid-shared",
                "email": "shared@example.com",
                "verified_email": True,
                "given_name": "Local",
                "family_name": "Walker",
            }
        }
        response = self._run_oauth_flow("google", google_userinfo)
        self.assertRedirects(response, "/")
        self.assertEqual(int(self.client.session["_auth_user_id"]), user.pk)
        self.assertTrue(
            SocialAccount.objects.filter(
                user=user, provider="google", uid="google-uid-shared"
            ).exists()
        )

    def test_connected_accounts_page_lists_and_disconnects_provider(self):
        user = get_user_model().objects.create_user(
            "linkeduser", "linked@example.com", "a-strong-pass-123"
        )
        EmailAddress.objects.create(
            user=user, email="linked@example.com", verified=True, primary=True
        )
        social = SocialAccount.objects.create(
            user=user, provider="google", uid="google-uid-remove"
        )
        self.client.force_login(user)

        page = self.client.get(reverse("socialaccount_connections"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Google")

        remove = self.client.post(
            reverse("socialaccount_connections"), {"account": social.pk}
        )
        self.assertRedirects(remove, reverse("socialaccount_connections"))
        self.assertFalse(SocialAccount.objects.filter(pk=social.pk).exists())

    def test_oauth_cancel_shows_graceful_error_page(self):
        start = self.client.post(reverse("google_login"))
        state = parse_qs(urlparse(start["Location"]).query)["state"][0]
        resp = self.client.get(
            reverse("google_callback"),
            {"error": "access_denied", "state": state},
            follow=True,
        )
        self.assertRedirects(resp, reverse("socialaccount_login_cancelled"))
        self.assertContains(resp, "Then <span>&amp;</span> There")
