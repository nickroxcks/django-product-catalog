"""Search page tests: URL params -> form -> QuerySet -> rendered page.

The filter logic itself is covered in test_querysets.py; these check the wiring, validation,
pagination and query count of the page.
"""

from decimal import Decimal

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from catalog.models import Category, Product, Tag
from catalog.views import ProductListView

pytestmark = pytest.mark.django_db

URL = reverse("catalog:product_list")


@pytest.fixture
def data():
    electrical = Category.objects.create(name="Electrical")
    plumbing = Category.objects.create(name="Plumbing")
    copper = Tag.objects.create(name="Copper")
    outdoor = Tag.objects.create(name="Outdoor")

    def make(name, sku, category, *tags):
        p = Product.objects.create(
            name=name, sku=sku, description="x", price=Decimal("9.99"), category=category
        )
        p.tags.add(*tags)

    make("Copper Pipe", "P-1", plumbing, copper)
    make("Copper Wire", "E-1", electrical, copper, outdoor)
    make("GFCI Receptacle", "E-2", electrical, outdoor)
    return {"electrical": electrical, "copper": copper, "outdoor": outdoor}


def names(response) -> list[str]:
    return [p.name for p in response.context["products"]]


def test_page_renders_all_products_with_category_and_tags(client, data):
    response = client.get(URL)
    assert response.status_code == 200
    assert names(response) == ["Copper Pipe", "Copper Wire", "GFCI Receptacle"]
    html = response.content.decode()
    assert "Electrical" in html
    assert "Copper, Outdoor" in html


def test_first_visit_defaults_tag_mode_to_any(client, data):
    response = client.get(URL)
    form = response.context["form"]
    assert form.is_valid()
    assert form.cleaned_data["tag_mode"] == "any"


def test_search_param(client, data):
    assert names(client.get(URL, {"q": "copper"})) == ["Copper Pipe", "Copper Wire"]


def test_category_param(client, data):
    response = client.get(URL, {"category": data["electrical"].pk})
    assert names(response) == ["Copper Wire", "GFCI Receptacle"]


def test_tags_any_is_default_mode(client, data):
    """No tag_mode in the URL (hand-typed or old link) behaves as 'any'."""
    response = client.get(URL, {"tags": [data["copper"].pk, data["outdoor"].pk]})
    assert names(response) == ["Copper Pipe", "Copper Wire", "GFCI Receptacle"]


def test_tags_all_mode(client, data):
    params = {"tags": [data["copper"].pk, data["outdoor"].pk], "tag_mode": "all"}
    assert names(client.get(URL, params)) == ["Copper Wire"]


def test_all_filters_combine(client, data):
    params = {
        "q": "copper",
        "category": data["electrical"].pk,
        "tags": data["outdoor"].pk,
        "tag_mode": "any",
    }
    assert names(client.get(URL, params)) == ["Copper Wire"]


@pytest.mark.parametrize(
    "params, field",
    [
        ({"tags": "999999"}, "tags"),  # id that doesn't exist (e.g. deleted tag, old bookmark)
        ({"tags": "abc"}, "tags"),  # not an id at all
        ({"category": "999999"}, "category"),
        ({"tag_mode": "some"}, "tag_mode"),
        ({"tag_mode": ""}, "tag_mode"),  # present but blank: default only fills a missing key
        ({"q": "x" * 201}, "q"),  # over max_length
    ],
)
def test_invalid_params_show_error_and_no_results(client, data, params, field):
    response = client.get(URL, params)
    assert response.status_code == 200
    assert field in response.context["form"].errors
    assert names(response) == []
    assert "No products match" in response.content.decode()


def test_no_results_message(client, data):
    response = client.get(URL, {"q": "thermostat"})
    assert names(response) == []
    assert "No products match" in response.content.decode()


def test_output_is_html_escaped(client, data):
    """Product text comes from the admin; the template must not render it as HTML."""
    Product.objects.create(
        name="<script>alert(1)</script>",
        sku="X-1",
        description="x",
        price=Decimal("1.00"),
        category=data["electrical"],
    )
    html = client.get(URL).content.decode()
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html


# --- pagination ----------------------------------------------------------------------------


def _bulk_products(count: int, category: Category) -> None:
    Product.objects.bulk_create(
        Product(
            name=f"Bulk {i:02d}",
            sku=f"B-{i:02d}",
            description="bulk item",
            price=Decimal("1.00"),
            category=category,
        )
        for i in range(count)
    )


def test_paginates(client, data):
    _bulk_products(ProductListView.paginate_by + 5, data["electrical"])
    first = client.get(URL)
    assert len(first.context["products"]) == ProductListView.paginate_by
    assert first.context["page_obj"].has_next()


def test_pagination_links_keep_filters(client, data):
    """Page 2 of a filtered search must still be filtered."""
    _bulk_products(ProductListView.paginate_by + 5, data["electrical"])
    response = client.get(URL, {"q": "bulk", "category": data["electrical"].pk})
    html = response.content.decode()
    # {% querystring %} copies the request's own params (no tag_mode here) and sets page.
    assert f"?q=bulk&amp;category={data['electrical'].pk}&amp;page=2" in html

    page2 = client.get(URL, {"q": "bulk", "category": data["electrical"].pk, "page": 2})
    assert len(page2.context["products"]) == 5
    assert all(n.startswith("Bulk") for n in names(page2))


@pytest.mark.parametrize("page", ["999", "abc", "0"])
def test_bad_page_number_is_404(client, data, page):
    """ListView's default: a page that doesn't exist is a 404."""
    assert client.get(URL, {"page": page}).status_code == 404


# --- query count ---------------------------------------------------------------------------


def _page_query_count(client, params=None) -> int:
    with CaptureQueriesContext(connection) as ctx:
        response = client.get(URL, params or {})
    assert response.status_code == 200
    return len(ctx.captured_queries)


def test_query_count_does_not_grow_with_products(client, data):
    """N+1 guard for the whole page: a full page of products costs the same as three."""
    small = _page_query_count(client)
    _bulk_products(ProductListView.paginate_by + 5, data["electrical"])
    Tag.objects.get(name="Copper").products.add(*Product.objects.filter(name__startswith="Bulk"))
    assert _page_query_count(client) == small


def test_query_count_with_filters_is_constant(client, data):
    params = {"tags": [data["copper"].pk], "category": data["electrical"].pk}
    small = _page_query_count(client, params)
    _bulk_products(ProductListView.paginate_by + 5, data["electrical"])
    data["copper"].products.add(*Product.objects.filter(name__startswith="Bulk"))
    assert _page_query_count(client, params) == small
