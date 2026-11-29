"""Forms for the catalog app."""

from django import forms

from .models import Category, Tag

TAG_MODE_CHOICES = [
    ("any", "Any selected tag"),
    ("all", "All selected tags"),
]


class ProductFilterForm(forms.Form):
    """Validates the search page's query string (?q=...&category=1&tags=2&tag_mode=any).

    Search, category and tags are optional: leaving them empty means "show everything".
    """

    q = forms.CharField(
        label="Search name or description",
        required=False,
        max_length=200,
        help_text="Every word must appear in the product's name or description.",
        widget=forms.TextInput(attrs={"placeholder": "e.g. copper pipe", "size": 40}),
    )
    # ModelMultipleChoiceField renders one checkbox per row of `queryset` (label = str(obj),
    # value = pk) and, on submit, rejects ids that don't exist. cleaned_data holds model objects.
    category = forms.ModelMultipleChoiceField(
        queryset=Category.objects.all(),
        required=False,
        widget=forms.CheckboxSelectMultiple,
    )
    tags = forms.ModelMultipleChoiceField(
        queryset=Tag.objects.all(),
        required=False,
        widget=forms.CheckboxSelectMultiple,
    )
    # Required, but the view fills in "any" when the query string has no tag_mode at all.
    tag_mode = forms.ChoiceField(label="Match", choices=TAG_MODE_CHOICES, widget=forms.RadioSelect)
