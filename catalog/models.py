from django.contrib.auth.models import AbstractUser
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import F, Q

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
    pass


# === HISTORICAL MAP ===
# One historical map image for a specific year. The four bounds fields tell the
# front end where to stretch the image over the live map (the corners of the
# overlay, in latitude and longitude).
class HistoricalMap(models.Model):
    # Basic info about the map
    title = models.CharField(max_length=200)
    year = models.PositiveIntegerField(
        db_index=True, validators=[MinValueValidator(1000), MaxValueValidator(9999)]
    )  # the year the map shows
    source = models.CharField(max_length=300, blank=True)  # where the map came from

    # The map image itself (ImageField needs Pillow installed)
    image = models.ImageField(upload_to="historical_maps/")

    # Bounding box: north and south are latitudes, east and west are longitudes
    north = models.FloatField(validators=LAT_VALIDATORS)
    south = models.FloatField(validators=LAT_VALIDATORS)
    east = models.FloatField(validators=LNG_VALIDATORS)
    west = models.FloatField(validators=LNG_VALIDATORS)

    # False means the image is stored but not aligned to the real world yet
    is_georeferenced = models.BooleanField(default=False)

    # Filled in by catalog.georef.apply_georeference(): where the image's
    # top-left, top-right, and bottom-left corners land, as [lat, lng] pairs.
    # The front end uses these three corners to draw the (possibly rotated) overlay.
    corners = models.JSONField(null=True, blank=True)

    # Average distance (meters) between where the control points were clicked
    # and where the fitted alignment puts them. Lower is better.
    rms_error = models.FloatField(null=True, blank=True)

    # Set automatically when the map is first added
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        # Show maps oldest to newest, then alphabetically
        ordering = ["year", "title"]
        # Speeds up the "which maps cover this spot" lookup
        indexes = [models.Index(fields=["south", "north", "west", "east"])]
        constraints = [
            models.CheckConstraint(
                condition=Q(north__gt=F("south"), north__lte=90.0, south__gte=-90.0),
                name="historicalmap_valid_lat_bounds",
            ),
            models.CheckConstraint(
                condition=Q(east__gt=F("west"), east__lte=180.0, west__gte=-180.0),
                name="historicalmap_valid_lng_bounds",
            ),
        ]

    # Rejects flipped bounds (for example north below south) in the admin site
    def clean(self):
        if (
            self.north is not None
            and self.south is not None
            and self.north <= self.south
        ):
            raise ValidationError("North must be greater than south.")
        if self.east is not None and self.west is not None and self.east <= self.west:
            raise ValidationError("East must be greater than west.")

    # How the map shows up in the admin list, like "Downtown Harrisonburg (1885)"
    def __str__(self):
        return f"{self.title} ({self.year})"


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
    x = models.FloatField(validators=[MinValueValidator(0.0)])
    y = models.FloatField(validators=[MinValueValidator(0.0)])

    # Matching position on the real-world map
    lat = models.FloatField(validators=LAT_VALIDATORS)
    lng = models.FloatField(validators=LNG_VALIDATORS)

    class Meta:
        # Keep points in the order they were added
        ordering = ["id"]

    # Shows up in the admin like "Harrisonburg Map (1878): (120, 340) -> 38.45000, -78.87000"
    def __str__(self):
        return f"{self.map}: ({self.x:.0f}, {self.y:.0f}) -> {self.lat:.5f}, {self.lng:.5f}"
