from django.contrib import admin, messages
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.urls import reverse
from django.utils.html import format_html

from .autoplace import try_auto_place
from .models import ControlPoint, HistoricalMap, MapVolume, User

# Django's standard user screens (safe password handling, group checkboxes),
# plus this project's extra fields. To make someone a map maker, open their
# user page and add them to the "Map makers" group; they don't need staff status.
@admin.register(User)
class UserAdmin(BaseUserAdmin):
    fieldsets = BaseUserAdmin.fieldsets + (
        ("Profile", {"fields": ("avatar", "favorite_maps", "favorite_volumes")}),
    )
    filter_horizontal = BaseUserAdmin.filter_horizontal + (
        "favorite_maps",
        "favorite_volumes",
    )
    list_display = BaseUserAdmin.list_display + ("is_map_maker",)
    list_filter = BaseUserAdmin.list_filter + ("groups",)

    @admin.display(boolean=True, description="Map maker")
    def is_map_maker(self, obj):
        return obj.groups.filter(name="Map makers").exists()


# Control points edited right inside a map's admin page
class ControlPointInline(admin.TabularInline):
    model = ControlPoint
    extra = 0


# Use a decorator to register and customize the HistoricalMap admin view
@admin.register(HistoricalMap)
class HistoricalMapAdmin(admin.ModelAdmin):
    # Define which columns appear in the list view
    list_display = (
        "title",
        "year",
        "volume",
        "is_georeferenced",
        "confidence",
        "rms_error",
        "created_at",
    )
    inlines = (ControlPointInline,)
    # Fitted values are computed by the georeference tool, so they're read-only here
    readonly_fields = (
        "added_by",
        "georeference_link",
        "area_covered",
        "corners",
        "rms_error",
        "confidence",
        "external_id",
    )
    # Add a sidebar to filter maps by status, year, or volume
    list_filter = ("is_georeferenced", "year", "volume")

    # New addition: Grouping fields into sections in the detail view
    fieldsets = (
        ("Basic Information", {"fields": ("title", "year", "source", "volume", "added_by")}),
        (
            "Map File",
            {
                "fields": ("image", "is_georeferenced"),
                "description": (
                    "After you save a new map, the app tries to place it "
                    "automatically (this works for GeoTIFF files that store their "
                    "own coordinates). If it can't, you'll get a link to the "
                    "georeferencing tool to place it by hand. The image can't be "
                    "changed once the map is saved: to use a different image, "
                    "delete this map and add a new one."
                ),
            },
        ),
        (
            "Georeferencing",
            {
                "description": (
                    "Filled in automatically when the map is placed; "
                    "nothing here needs typing."
                ),
                "fields": (
                    "georeference_link",
                    "area_covered",
                    "corners",
                    "rms_error",
                    "confidence",
                    "external_id",
                ),
            },
        ),
    )

    # The image is chosen once, when the map is added. Its control points are
    # measured in that image's pixels, so swapping in another picture would
    # leave the map misplaced. To use a different image, delete the map and add
    # a new one (deleting still works as usual).
    def get_readonly_fields(self, request, obj=None):
        fields = super().get_readonly_fields(request, obj)
        return (*fields, "image") if obj is not None else fields

    # When a new map is added, try to place it automatically; if that can't be
    # done, point staff at the manual tool instead
    def save_model(self, request, obj, form, change):
        if not change:
            obj.added_by = request.user
        super().save_model(request, obj, form, change)
        if change or "image" not in form.changed_data:
            return
        try:
            result = try_auto_place(obj)
        except (OSError, ValueError) as error:
            result = "manual"
            messages.warning(request, f"Automatic placement failed: {error}")
        tool = reverse("georeference", args=[obj.pk])
        if result == "placed":
            messages.success(
                request,
                f"“{obj}” was placed automatically from the coordinates stored in its file.",
            )
        elif result in ("manual", "converted"):
            messages.warning(
                request,
                format_html(
                    "“{}” couldn't be placed automatically. "
                    '<a href="{}">Place it by hand with the georeferencing tool</a>.',
                    obj,
                    tool,
                ),
            )

    # The bounding box the fit worked out, shown read-only (never typed in)
    @admin.display(description="Area covered")
    def area_covered(self, obj):
        if obj.north is None:
            return "Not placed yet."
        return (
            f"{obj.south:.5f} to {obj.north:.5f} latitude, "
            f"{obj.west:.5f} to {obj.east:.5f} longitude"
        )

    # A link from the admin page to the click-to-align tool
    @admin.display(description="Georeference tool")
    def georeference_link(self, obj):
        if not obj.pk:
            return "Save the map first."
        url = reverse("georeference", args=[obj.pk])
        return format_html('<a href="{}">Open the georeferencing tool</a>', url)


# The sheets of a volume, listed on the volume's admin page (edit each sheet on its own page)
class SheetInline(admin.TabularInline):
    model = HistoricalMap
    fields = ("title", "is_georeferenced", "confidence", "rms_error")
    readonly_fields = fields
    extra = 0
    show_change_link = True
    can_delete = False


@admin.register(MapVolume)
class MapVolumeAdmin(admin.ModelAdmin):
    list_display = ("title", "year", "sheet_count", "external_id")
    list_filter = ("year",)
    inlines = (SheetInline,)

    @admin.display(description="Sheets")
    def sheet_count(self, obj):
        return obj.sheets.count()
