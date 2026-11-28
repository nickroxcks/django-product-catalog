"""ProductQuerySet tests: search, category/tag filters, chaining, and N+1 guard for listing."""

from dataclasses import dataclass
from decimal import Decimal

import pytest

from catalog.models import Category, Product, Tag

pytestmark = pytest.mark.django_db


@dataclass
class Catalog:
    electrical: Category
    plumbing: Category
    hvac: Category
    copper: Tag
    outdoor: Tag
    indoor: Tag
    unused: Tag


def _product(name: str, sku: str, description: str, category: Category, *tags: Tag) -> Product:
    product = Product.objects.create(
        name=name, sku=sku, description=description, price=Decimal("1.00"), category=category
    )
    product.tags.add(*tags)
    return product


@pytest.fixture
def catalog() -> Catalog:
    """Four products chosen so each test below can tell a right answer from a wrong one."""
    c = Catalog(
        electrical=Category.objects.create(name="Electrical"),
        plumbing=Category.objects.create(name="Plumbing"),
        hvac=Category.objects.create(name="HVAC"),
        copper=Tag.objects.create(name="Copper"),
        outdoor=Tag.objects.create(name="Outdoor"),
        indoor=Tag.objects.create(name="Indoor"),
        unused=Tag.objects.create(name="Unused"),
    )
    _product("Copper Pipe", "PLB-1", "Type L copper pipe, 10ft", c.plumbing, c.copper, c.indoor)
    _product("Copper Wire", "ELE-1", "Solid bare ground wire", c.electrical, c.copper, c.outdoor)
    _product("GFCI Receptacle", "ELE-2", "Weather-resistant 15A outlet", c.electrical, c.outdoor)
    _product("Furnace Filter", "HVC-1", "MERV 11 pleated filter", c.hvac)  # no tags
    return c


ALL = ["Copper Pipe", "Copper Wire", "Furnace Filter", "GFCI Receptacle"]


def names(qs) -> list[str]:
    # A list, not a set, so a product returned twice (duplicate join rows) fails the test.
    # Order is stable because Product.Meta.ordering = ["name"].
    return [p.name for p in qs]


# --- in_categories -------------------------------------------------------------------------


def test_in_categories_single(catalog):
    assert names(Product.objects.in_categories([catalog.electrical.id])) == [
        "Copper Wire",
        "GFCI Receptacle",
    ]


def test_in_categories_multiple_is_union(catalog):
    qs = Product.objects.in_categories([catalog.plumbing.id, catalog.hvac.id])
    assert names(qs) == ["Copper Pipe", "Furnace Filter"]


@pytest.mark.parametrize("empty", [[], None])
def test_in_categories_empty_means_no_filter(catalog, empty):
    assert names(Product.objects.in_categories(empty)) == ALL


def test_in_categories_unknown_id_returns_nothing(catalog):
    """An id that doesn't exist is not an error, it just matches nothing."""
    assert names(Product.objects.in_categories([999_999])) == []


# --- search --------------------------------------------------------------------------------


@pytest.mark.parametrize("blank", ["", "   ", None])
def test_search_blank_means_no_filter(catalog, blank):
    assert names(Product.objects.search(blank)) == ALL


def test_search_matches_name(catalog):
    assert names(Product.objects.search("copper")) == ["Copper Pipe", "Copper Wire"]


def test_search_matches_description_only(catalog):
    """'pleated' is only in Furnace Filter's description, not its name."""
    assert names(Product.objects.search("pleated")) == ["Furnace Filter"]


def test_search_is_case_insensitive(catalog):
    assert names(Product.objects.search("cOPPER")) == ["Copper Pipe", "Copper Wire"]


def test_search_is_substring_match(catalog):
    """Documents the chosen behaviour: 'recep' matches 'Receptacle' (icontains, not whole word)."""
    assert names(Product.objects.search("recep")) == ["GFCI Receptacle"]


def test_search_every_word_must_match(catalog):
    """AND across words: 'copper' matches two products, 'ground' narrows it to one."""
    assert names(Product.objects.search("copper ground")) == ["Copper Wire"]


def test_search_words_can_match_different_fields(catalog):
    """'copper' is in the name, 'ground' only in the description; still a match."""
    assert names(Product.objects.search("ground copper")) == ["Copper Wire"]


def test_search_one_missing_word_excludes_product(catalog):
    """Would pass with OR across words and fail with AND, which is what we want to pin down."""
    assert names(Product.objects.search("copper furnace")) == []


def test_search_collapses_extra_whitespace(catalog):
    """Splitting on single spaces would produce '' terms; str.split() with no args avoids that."""
    assert names(Product.objects.search("  copper    wire  ")) == ["Copper Wire"]


def test_search_no_match(catalog):
    assert names(Product.objects.search("thermostat")) == []


@pytest.mark.parametrize("wildcard", ["%", "_"])
def test_search_treats_sql_wildcards_literally(catalog, wildcard):
    """icontains escapes LIKE wildcards; a hand-rolled LIKE would match everything here."""
    assert names(Product.objects.search(wildcard)) == []


# --- with_tags -----------------------------------------------------------------------------


def test_with_tags_any_single(catalog):
    assert names(Product.objects.with_tags([catalog.outdoor.id])) == [
        "Copper Wire",
        "GFCI Receptacle",
    ]


def test_with_tags_any_default_mode(catalog):
    """mode defaults to 'any'."""
    ids = [catalog.indoor.id, catalog.outdoor.id]
    assert names(Product.objects.with_tags(ids)) == names(
        Product.objects.with_tags(ids, mode="any")
    )


def test_with_tags_any_no_duplicates(catalog):
    """Copper Wire has both tags, so the join yields it twice unless the query is distinct."""
    qs = Product.objects.with_tags([catalog.copper.id, catalog.outdoor.id], mode="any")
    assert names(qs) == ["Copper Pipe", "Copper Wire", "GFCI Receptacle"]


def test_with_tags_any_count_has_no_duplicates(catalog):
    """.count() goes through a different SQL path than iteration, so check it separately."""
    qs = Product.objects.with_tags([catalog.copper.id, catalog.outdoor.id], mode="any")
    assert qs.count() == 3


def test_with_tags_all_requires_every_tag(catalog):
    """Only Copper Wire has both Copper and Outdoor."""
    qs = Product.objects.with_tags([catalog.copper.id, catalog.outdoor.id], mode="all")
    assert names(qs) == ["Copper Wire"]


def test_with_tags_all_single_tag_same_as_any(catalog):
    qs = Product.objects.with_tags([catalog.copper.id], mode="all")
    assert names(qs) == ["Copper Pipe", "Copper Wire"]


def test_with_tags_all_no_product_has_every_tag(catalog):
    qs = Product.objects.with_tags([catalog.indoor.id, catalog.outdoor.id], mode="all")
    assert names(qs) == []


def test_with_tags_all_ignores_duplicate_ids(catalog):
    """[copper, copper] means 'has copper'. Catches a Count(...) == len(ids) bug."""
    qs = Product.objects.with_tags([catalog.copper.id, catalog.copper.id], mode="all")
    assert names(qs) == ["Copper Pipe", "Copper Wire"]


@pytest.mark.parametrize("mode", ["any", "all"])
@pytest.mark.parametrize("empty", [[], None])
def test_with_tags_empty_means_no_filter(catalog, mode, empty):
    assert names(Product.objects.with_tags(empty, mode=mode)) == ALL


@pytest.mark.parametrize("mode", ["any", "all"])
def test_with_tags_unused_tag_returns_nothing(catalog, mode):
    assert names(Product.objects.with_tags([catalog.unused.id], mode=mode)) == []


def test_with_tags_invalid_mode_raises(catalog):
    """A typo'd mode should fail loudly, not silently fall back to 'any'."""
    with pytest.raises(ValueError):
        Product.objects.with_tags([catalog.copper.id], mode="some")


# --- chaining ------------------------------------------------------------------------------


def test_filters_chain_with_and(catalog):
    """search AND category AND tags together."""
    qs = (
        Product.objects.search("copper")
        .in_categories([catalog.electrical.id])
        .with_tags([catalog.outdoor.id])
    )
    assert names(qs) == ["Copper Wire"]


def test_chain_order_does_not_matter(catalog):
    a = Product.objects.search("copper").in_categories([catalog.plumbing.id])
    b = Product.objects.in_categories([catalog.plumbing.id]).search("copper")
    assert names(a) == names(b) == ["Copper Pipe"]


def test_tags_all_chains_with_other_filters(catalog):
    """'all' mode is the likeliest to break when combined (annotations, GROUP BY)."""
    qs = (
        Product.objects.with_tags([catalog.copper.id, catalog.outdoor.id], mode="all")
        .search("wire")
        .in_categories([catalog.electrical.id])
    )
    assert names(qs) == ["Copper Wire"]
    assert qs.count() == 1


# --- for_listing ---------------------------------------------------------------------------


def test_for_listing_returns_same_rows(catalog):
    assert names(Product.objects.for_listing()) == ALL


def _render_like_template(qs) -> list[tuple[str, str, list[str]]]:
    # Touch everything the listing template will: the product, its category, its tags.
    return [(p.name, p.category.name, [t.name for t in p.tags.all()]) for p in qs]


def test_for_listing_loads_related_data(catalog):
    rows = _render_like_template(Product.objects.for_listing())
    assert ("Copper Wire", "Electrical", ["Copper", "Outdoor"]) in rows
    assert ("Furnace Filter", "HVAC", []) in rows


def test_for_listing_query_count_is_constant(catalog, django_assert_num_queries):
    """N+1 guard: 1 query for products + category (JOIN), 1 for all their tags (prefetch).

    Without for_listing() this would be 1 + 4 (categories) + 4 (tags) = 9 queries.
    """
    for i in range(10):
        _product(f"Extra {i}", f"EXT-{i}", "x", catalog.hvac, catalog.copper)
    with django_assert_num_queries(2):
        _render_like_template(Product.objects.for_listing())


def test_for_listing_after_filters_keeps_query_count(catalog, django_assert_num_queries):
    qs = Product.objects.search("copper").with_tags([catalog.copper.id]).for_listing()
    with django_assert_num_queries(2):
        rows = _render_like_template(qs)
    assert [r[0] for r in rows] == ["Copper Pipe", "Copper Wire"]
