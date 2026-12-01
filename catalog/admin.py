from django.contrib import admin, messages
from django.urls import reverse
from django.utils.html import format_html

from .autoplace import try_auto_place
from .models import ControlPoint, HistoricalMap, MapVolume, User

# Register your models here.
admin.site.register(User)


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
        "georeference_link",
        "corners",
        "rms_error",
        "confidence",
        "external_id",
    )
    # Add a sidebar to filter maps by status, year, or volume
    list_filter = ("is_georeferenced", "year", "volume")

    # New addition: Grouping fields into sections in the detail view
    fieldsets = (
        ("Basic Information", {"fields": ("title", "year", "source", "volume")}),
        ("Map File", {"fields": ("image", "is_georeferenced")}),
        ("Bounding Box Coordinates", {"fields": ("north", "south", "east", "west")}),
        (
            "Georeferencing",
            {
                "fields": (
                    "georeference_link",
                    "corners",
                    "rms_error",
                    "confidence",
                    "external_id",
                )
            },
        ),
    )

    # After a new image is uploaded, try to place it automatically; if that can't
    # be done, point staff at the manual tool instead
    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        if "image" not in form.changed_data:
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
