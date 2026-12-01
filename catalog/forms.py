# catalog/forms.py
from dbm import error
import math
from django import forms
from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _


class MapSearchForm(forms.Form):
    query = forms.CharField(
        label=_("Search by place"),
        required=False,
        max_length=100,
        widget=forms.TextInput(
            attrs={"placeholder": "Search places/names of maps (e.g., Harrisonburg)..."}
        ),
    )
    year = forms.IntegerField(
        label=_("Year"),
        required=False,
        min_value=1000,
        max_value=9999,
        error_messages={
            "min_value": _("Please enter a valid 4-digit year (1000–9999)."),
            "max_value": _("Please enter a valid 4-digit year (1000–9999)."),
            "invalid": _("Please enter a whole number for the year."),
        },
        widget=forms.NumberInput(
            attrs={
                "placeholder": _("Year"),
            }
        ),
    )
    lat = forms.FloatField(
        label=_("Latitude"),
        required=False,
        min_value=-90.0,
        max_value=90.0,
        error_messages={
            "min_value": _("Latitude must be between -90 and 90 degrees."),
            "max_value": _("Latitude must be between -90 and 90 degrees."),
        },
        widget=forms.NumberInput(attrs={"placeholder": _("Latitude"), "step": "any"}),
    )
    lng = forms.FloatField(
        label=_("Longitude"),
        required=False,
        min_value=-180.0,
        max_value=180.0,
        error_messages={
            "min_value": _("Longitude must be between -180 and 180 degrees."),
            "max_value": _("Longitude must be between -180 and 180 degrees."),
        },
        widget=forms.NumberInput(attrs={"placeholder": _("Longitude"), "step": "any"}),
    )

    # You should still keep your clean() methods below this as a backend security fallback!

    def clean_lat(self):
        lat = self.cleaned_data.get("lat")
        if lat is not None and not math.isfinite(lat):
            raise ValidationError(_("Latitude must be a finite number."))
        return lat

    def clean_lng(self):
        lng = self.cleaned_data.get("lng")
        if lng is not None and not math.isfinite(lng):
            raise ValidationError(_("Longitude must be a finite number."))
        return lng

    def clean(self):
        cleaned_data = super().clean()
        lat = cleaned_data.get("lat")
        lng = cleaned_data.get("lng")

        # Require both coordinates if either one is provided
        if (lat is None) != (lng is None):
            raise ValidationError(
                _("Please enter both latitude and longitude to search by coordinates.")
            )
        return cleaned_data
