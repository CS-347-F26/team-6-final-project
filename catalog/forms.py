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
