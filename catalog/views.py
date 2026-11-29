"""Views for the catalog app."""

from django.views.generic import ListView

from .forms import ProductFilterForm
from .models import Product


class ProductListView(ListView):
    """Product search page: filter form on top, paginated results below."""

    template_name = "catalog/product_list.html"
    context_object_name = "products"
    paginate_by = 10

    def get_queryset(self):
        # request.GET is read-only, so copy it to fill in the default match mode. That covers a
        # first visit (empty query string) and links like ?page=2 that carry no tag_mode.
        data = self.request.GET.copy()
        data.setdefault("tag_mode", "any")
        self.form = ProductFilterForm(data)

        if self.form.is_valid():
            data = self.form.cleaned_data
            products = (
                Product.objects.search(data["q"])
                .in_categories([c.pk for c in data["category"]])
                .with_tags([t.pk for t in data["tags"]], mode=data["tag_mode"])
            )
        else:
            # Invalid input (e.g. a deleted tag id in an old bookmark): show the form errors and
            # no results rather than silently ignoring the filter the user asked for.
            products = Product.objects.none()

        return products.for_listing()

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["form"] = self.form
        return context
