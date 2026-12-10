# catalog/forms.py
import math

from django import forms
from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _


class MapSearchForm(forms.Form):
    query = forms.CharField(
        label=_("Search by place"),
        required=False,
        max_length=100,
        error_messages={
            "invalid": _("Please enter a valid search query."),
            "max_length": _("Search query must be 100 characters or fewer."),
        },
        widget=forms.TextInput(
            attrs={
                "placeholder": _("Search places (e.g., Harrisonburg)..."),
                "maxlength": "100",
            }
        ),
    )
    year = forms.IntegerField(
        label=_("Year"),
        required=False,
        min_value=1000,
        max_value=9999,
        error_messages={
            "invalid": _("Year must be a valid integer."),
            "min_value": _("Please enter a valid 4-digit year."),
            "max_value": _("Please enter a valid 4-digit year."),
        },
        widget=forms.NumberInput(
            attrs={
                "placeholder": _("Year"),
                "min": "1000",
                "max": "9999",
                "data-validation-msg": _("Please enter a valid 4-digit year."),
            }
        ),
    )
    lat = forms.FloatField(
        label=_("Latitude"),
        required=False,
        min_value=-90.0,
        max_value=90.0,
        error_messages={
            "invalid": _("Latitude must be a valid number."),
            "min_value": _("Latitude must be between -90 and 90 degrees."),
            "max_value": _("Latitude must be between -90 and 90 degrees."),
        },
        widget=forms.NumberInput(
            attrs={
                "placeholder": _("Latitude"),
                "min": "-90",
                "max": "90",
                "step": "any",
                "data-validation-msg": _("Latitude must be between -90 and 90 degrees."),
            }
        ),
    )
    lng = forms.FloatField(
        label=_("Longitude"),
        required=False,
        min_value=-180.0,
        max_value=180.0,
        error_messages={
            "invalid": _("Longitude must be a valid number."),
            "min_value": _("Longitude must be between -180 and 180 degrees."),
            "max_value": _("Longitude must be between -180 and 180 degrees."),
        },
        widget=forms.NumberInput(
            attrs={
                "placeholder": _("Longitude"),
                "min": "-180",
                "max": "180",
                "step": "any",
                "data-validation-msg": _(
                    "Longitude must be between -180 and 180 degrees."
                ),
            }
        ),
    )

    # How the catalog is ordered and which kind of entry it shows. The defaults
    # use an empty value so the search script leaves them out of the address.
    SORT_CHOICES = (
        ("", _("Oldest first")),
        ("newest", _("Newest first")),
        ("title", _("Title A–Z")),
    )
    KIND_CHOICES = (
        ("", _("All maps")),
        ("sets", _("Map sets (like Sanborn atlases)")),
        ("single", _("Single maps")),
    )
    sort = forms.ChoiceField(label=_("Sort"), choices=SORT_CHOICES, required=False)
    kind = forms.ChoiceField(label=_("Show"), choices=KIND_CHOICES, required=False)

    def clean_year(self):
        year = self.cleaned_data.get("year")
        if year is not None and (year < 1000 or year > 9999):
            raise ValidationError(_("Please enter a valid 4-digit year."))
        return year

    def clean_lat(self):
        lat = self.cleaned_data.get("lat")
        if lat is not None:
            if not math.isfinite(lat):
                raise ValidationError(_("Latitude must be a finite number."))
            if lat < -90.0 or lat > 90.0:
                raise ValidationError(_("Latitude must be between -90 and 90 degrees."))
        return lat

    def clean_lng(self):
        lng = self.cleaned_data.get("lng")
        if lng is not None:
            if not math.isfinite(lng):
                raise ValidationError(_("Longitude must be a finite number."))
            if lng < -180.0 or lng > 180.0:
                raise ValidationError(
                    _("Longitude must be between -180 and 180 degrees.")
                )
        return lng

    def clean(self):
        cleaned_data = super().clean()
        lat = cleaned_data.get("lat")
        lng = cleaned_data.get("lng")

        # Require both coordinates together when neither coordinate already failed field validation
        if (
            not self.has_error("lat")
            and not self.has_error("lng")
            and (lat is None) != (lng is None)
        ):
            raise ValidationError(
                _("Both latitude and longitude must be provided together.")
            )
        return cleaned_data


# Fields a signed-in user can change about themselves on /profile/edit/.
# Username and email are handled by allauth (/accounts/email/) so email
# verification stays in one place.
class ProfileForm(forms.ModelForm):
    class Meta:
        # Imported here to avoid a circular import at module load
        from .models import User

        model = User
        fields = ["first_name", "last_name", "avatar"]
        labels = {
            "first_name": _("First name"),
            "last_name": _("Last name"),
            "avatar": _("Profile picture"),
        }
        widgets = {"avatar": forms.ClearableFileInput(attrs={"accept": "image/*"})}

    # Keep uploads small; ImageField already rejects files that aren't images
    MAX_AVATAR_BYTES = 2 * 1024 * 1024

    def clean_avatar(self):
        avatar = self.cleaned_data.get("avatar")
        if avatar and getattr(avatar, "size", 0) > self.MAX_AVATAR_BYTES:
            raise ValidationError(_("Profile pictures must be 2 MB or smaller."))
        return avatar


# The public "Add a map" form for map makers (/maps/new/). Same fields staff fill
# in on the admin's "Basic information" and "Map file" sections; placement on
# the map happens afterwards (automatically for GeoTIFFs, or with the tool).
class HistoricalMapForm(forms.ModelForm):
    class Meta:
        from .models import HistoricalMap

        model = HistoricalMap
        fields = ["title", "year", "source", "volume", "image"]
        labels = {
            "title": _("Title"),
            "year": _("Year the map shows"),
            "source": _("Source"),
            "volume": _("Volume (optional)"),
            "image": _("Map image"),
        }
        help_texts = {
            "source": _("Where the map came from, e.g. a library or archive."),
            "volume": _("Only for a sheet that belongs to a set, like a Sanborn atlas."),
            "image": _(
                "A scan of the map (JPEG, PNG, WebP, or GeoTIFF). "
                "GeoTIFFs that store their own coordinates are placed automatically."
            ),
        }
        widgets = {
            "year": forms.NumberInput(attrs={"min": "1000", "max": "9999"}),
            "image": forms.ClearableFileInput(
                attrs={"accept": "image/*,.tif,.tiff"}
            ),
        }

    MAX_IMAGE_BYTES = 50 * 1024 * 1024

    def clean_image(self):
        image = self.cleaned_data.get("image")
        if image and getattr(image, "size", 0) > self.MAX_IMAGE_BYTES:
            raise ValidationError(_("Map images must be 50 MB or smaller."))
        return image


# Editing an existing map (/maps/<id>/edit/). The image can't be swapped: the
# map's placement points are measured in that image's pixels (same rule as the
# admin). To use a different image, delete the map and add it again.
class HistoricalMapEditForm(HistoricalMapForm):
    class Meta(HistoricalMapForm.Meta):
        fields = ["title", "year", "source", "volume"]
