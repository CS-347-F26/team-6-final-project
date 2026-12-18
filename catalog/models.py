from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import F, Q
from django.urls import reverse

YEAR_VALIDATORS = [MinValueValidator(1000), MaxValueValidator(9999)]
LAT_VALIDATORS = [MinValueValidator(-90.0), MaxValueValidator(90.0)]
LNG_VALIDATORS = [MinValueValidator(-180.0), MaxValueValidator(180.0)]


# === USER ===
# Custom user model. It's empty on purpose. Django's AbstractUser already gives us
# id, username, email, a hashed password, and date_joined, which covers everything
# in the project plan's User object. Having our own class means we can add fields
# later without a painful migration.
# IMPORTANT: set AUTH_USER_MODEL = "<your_app_name>.User" in settings.py BEFORE
# running your first migration.
class User(AbstractUser):
    # Optional profile picture, uploaded on /profile/edit/ (stored under media/avatars/)
    # Under media/uploads/, the folder the deployed site keeps across deploys
    avatar = models.ImageField(upload_to="uploads/avatars/", blank=True)

    # Maps the user has starred. Uses a string reference because HistoricalMap
    # is defined further down this file.
    favorite_maps = models.ManyToManyField(
        "HistoricalMap", blank=True, related_name="favorited_by"
    )
    # Volumes (sets of sheets shown as one button on the map page) the user has starred
    favorite_volumes = models.ManyToManyField(
        "MapVolume", blank=True, related_name="favorited_by"
    )


# === MAP VOLUME ===
# A set of sheets published together that only make sense side by side, like the
# 1907 Sanborn fire insurance atlas of Harrisonburg (one sheet per few blocks).
# The map page shows a volume as one button that lays all of its sheets down at once.
class MapVolume(models.Model):
    title = models.CharField(max_length=200)
    year = models.PositiveIntegerField(db_index=True, validators=YEAR_VALIDATORS)
    # Where the sheets and their placement came from, including any required credit
    source = models.CharField(max_length=300, blank=True)
    # Credit the data's license requires on screen while the volume is shown
    # (for mapsnap: "© OpenStreetMap contributors and mapsnap")
    credit = models.CharField(max_length=300, blank=True)
    # Where it was imported from (a mapsnap volume like "sanborn09029_005", or the
    # address of an Allmaps annotation file), so re-importing updates instead of duplicating
    external_id = models.CharField(max_length=500, unique=True, null=True, blank=True)

    class Meta:
        ordering = ["year", "title"]

    def __str__(self):
        return f"{self.title} ({self.year})"


# === HISTORICAL MAP ===
# One historical map image for a specific year. Once it's placed (automatically
# or with the georeferencing tool), `corners` says where to draw it over the
# live map and the four bounds fields say what area it covers.
class HistoricalMap(models.Model):
    # Basic info about the map
    title = models.CharField(max_length=200)
    year = models.PositiveIntegerField(db_index=True, validators=YEAR_VALIDATORS)  # the year the map shows
    source = models.CharField(max_length=300, blank=True)  # where the map came from

    # The map image itself (ImageField needs Pillow installed)
    # Uploads go under media/uploads/, which the deployed site keeps on the VM's
    # disk across deploys. Maps that ship with the project (seed migrations,
    # import_mapsnap) live in media/historical_maps/ and are committed to git.
    image = models.ImageField(upload_to="uploads/historical_maps/")

    # Bounding box of the placed map: north and south are latitudes, east and
    # west are longitudes. Never typed in: catalog.georef.apply_georeference()
    # fills them in from the fit. Empty until the map is placed. The About page's
    # "maps covering this spot" search uses them.
    north = models.FloatField(null=True, blank=True, editable=False, validators=LAT_VALIDATORS)
    south = models.FloatField(null=True, blank=True, editable=False, validators=LAT_VALIDATORS)
    east = models.FloatField(null=True, blank=True, editable=False, validators=LNG_VALIDATORS)
    west = models.FloatField(null=True, blank=True, editable=False, validators=LNG_VALIDATORS)

    # False means the image is stored but not aligned to the real world yet
    is_georeferenced = models.BooleanField(default=False)

    # Filled in by catalog.georef.apply_georeference(): where the image's
    # top-left, top-right, and bottom-left corners land, as [lat, lng] pairs.
    # The front end uses these three corners to draw the (possibly rotated) overlay.
    corners = models.JSONField(null=True, blank=True)

    # Average distance (meters) between where the control points were clicked
    # and where the fitted alignment puts them. Lower is better.
    rms_error = models.FloatField(null=True, blank=True)

    # The volume this sheet belongs to (empty for a map that stands on its own)
    volume = models.ForeignKey(
        MapVolume,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="sheets",
    )

    # Where an imported sheet came from (its annotation id), so a re-import updates it
    external_id = models.CharField(max_length=500, unique=True, null=True, blank=True)

    # For imported placements: how sure the source was (0 to 1). Empty for hand-placed maps.
    confidence = models.FloatField(null=True, blank=True)

    # Set automatically when the map is first added
    created_at = models.DateTimeField(auto_now_add=True)

    # Who uploaded the map (empty for seeded/imported maps, or if that account
    # was deleted). Map makers may place only the maps they added.
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        editable=False,
        related_name="maps_added",
    )

    class Meta:
        # Show maps oldest to newest, then alphabetically
        ordering = ("year", "title")
        # Speeds up the "which maps cover this spot" lookup
        indexes = (models.Index(fields=["south", "north", "west", "east"]),)
        constraints = (
            models.CheckConstraint(
                condition=(
                    Q(north__isnull=True, south__isnull=True)
                    | Q(north__gt=F("south"), north__lte=90.0, south__gte=-90.0)
                ),
                name="historical_map_valid_lat_bounds",
            ),
            models.CheckConstraint(
                condition=(
                    Q(east__isnull=True, west__isnull=True)
                    | Q(east__gt=F("west"), east__lte=180.0, west__gte=-180.0)
                ),
                name="historical_map_valid_lng_bounds",
            ),
            models.CheckConstraint(
                condition=Q(year__gte=1000, year__lte=9999),
                name="historical_map_valid_year",
            ),
        )

    # How the map shows up in the admin list, like "Downtown Harrisonburg (1885)"
    def __str__(self):
        return f"{self.title} ({self.year})"

    def get_absolute_url(self):
        """Return the canonical RESTful URL for this historical map."""
        return reverse("map_detail", args=[self.pk])

    # May this user open the georeferencing tool for this map? Admins (staff) can
    # place any map; map makers (who can edit maps) only the ones they added.
    def can_be_placed_by(self, user):
        if not user.is_authenticated:
            return False
        if user.is_staff:
            return True
        return (
            self.added_by_id is not None
            and self.added_by_id == user.pk
            and user.has_perm("catalog.change_historicalmap")
        )


# === CONTROL POINT ===
# One matching pair used to georeference a map: a pixel on the scanned image
# (x, y, measured from the image's top-left corner) and the real-world spot it
# shows (lat, lng). Three or more of these are enough to align a map.
class ControlPoint(models.Model):
    # The map this point belongs to; deleting the map deletes its points
    map = models.ForeignKey(
        HistoricalMap, on_delete=models.CASCADE, related_name="control_points"
    )

    # Position on the scanned image, in pixels
    x = models.FloatField()
    y = models.FloatField()

    # Matching position on the real-world map
    lat = models.FloatField(validators=LAT_VALIDATORS)
    lng = models.FloatField(validators=LNG_VALIDATORS)

    class Meta:
        # Keep points in the order they were added
        ordering = ["id"]

    # Shows up in the admin like "Harrisonburg Map (1878): (120, 340) -> 38.45000, -78.87000"
    def __str__(self):
        return f"{self.map}: ({self.x:.0f}, {self.y:.0f}) -> {self.lat:.5f}, {self.lng:.5f}"
