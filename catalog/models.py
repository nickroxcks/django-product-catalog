"""Catalog models: Category, Tag, Product.

Primary keys: no model declares one, so Django adds an auto-incrementing `id` (BigAutoField,
from DEFAULT_AUTO_FIELD in config/settings.py) to each.
"""

from django.db import models
from django.db.models import Q, UniqueConstraint
from django.db.models.functions import Lower


class Category(models.Model):
    name = models.CharField(max_length=100)
    description = models.TextField(blank=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            UniqueConstraint(
                Lower("name"),
                name="unique_category_name_ci",
                violation_error_message="A category with this case-insensitive name already exists",
            )
        ]

    def __str__(self):
        return self.name


class Tag(models.Model):
    name = models.CharField(max_length=100)

    class Meta:
        ordering = ["name"]
        constraints = [
            UniqueConstraint(
                Lower("name"),
                name="unique_tag_name_ci",
                violation_error_message="A tag with this name already exists (case-insensitive).",
            )
        ]

    def __str__(self):
        return self.name


class ProductQuerySet(models.QuerySet):
    """Chainable search/filter queries for the product listing page.

    Each method returns a new QuerySet (no SQL runs until it's iterated), so they chain in any
    order: Product.objects.search(...).in_categories(...).with_tags(...).for_listing()
    """

    def in_categories(self, category_ids):
        """Keep products in any of the given categories. Empty means no filter."""
        if not category_ids:
            return self
        return self.filter(category_id__in=category_ids)

    def search(self, query: str | None) -> "ProductQuerySet":
        """Keep products whose name or description contains every word of `query`.

        The query is split on whitespace. Each word must appear in the name OR the description
        (case-insensitive substring), and every word must match. Blank or None means no filter.

        Browser:  GET /?q=copper+wire
        Python:   Product.objects.search("copper wire")
        Database: WHERE (name LIKE '%copper%' OR description LIKE '%copper%')
                    AND (name LIKE '%wire%' OR description LIKE '%wire%')

        A LIKE with a leading wildcard can't use an index, so this scans the whole table. Fine
        at this size; on a large catalog, Postgres full-text search (SearchVector) or a pg_trgm
        trigram index would be the next step.
        """
        if not query:
            return self
        # split() with no argument also drops repeated/leading/trailing spaces, so "   " -> [].
        # With no words, q stays an empty Q(), which filter() treats as "no condition".
        words = query.split()
        q = Q()

        # icontains = case-insensitive LIKE '%word%'; Django escapes % and _ in the word.
        for word in words:
            q &= Q(name__icontains=word) | Q(description__icontains=word)
        return self.filter(q)

    def with_tags(self, tag_ids, mode="any"):
        """Filter by tag primary keys. 'any': at least one of the tags; 'all': every one of them.

        Empty or None `tag_ids` means no filter. Raises ValueError if tags are given with a mode
        other than 'any' or 'all'.

        Tags live in the many-to-many join table, one row per (product, tag) pair:

        +----------------------+--------------+
        | product              | tag_id       |
        +----------------------+--------------+
        | Brass Sweat Coupling | 14 (Copper)  |
        | Brass Sweat Coupling | 15 (Brass)   |
        | Copper Pipe          | 14 (Copper)  |
        +----------------------+--------------+

        Each product should appear only once in the results, however many of its tags match.

        'any' joins the table once with tag_id IN (...), so a product matching two of the
        selected tags (the coupling, for 14 and 15) comes back twice; .distinct() collapses those
        duplicate rows.

        'all' chains one .filter() per tag. Each .filter() on a multi-valued relation gets its
        own JOIN, so every tag is checked against a separate join-table row (conditions inside
        a single filter() would all have to hold for the same row, which can never match two
        different tag ids). Each JOIN is pinned to one tag and a product has a given tag at most
        once, so no duplicates and no .distinct() needed.

        The search page's form validates the ids and passes them in as a list of ints.
        """
        if not tag_ids:
            return self
        if mode == "any":
            return self.filter(tags__id__in=tag_ids).distinct()
        elif mode == "all":
            qs = self
            for t in tag_ids:
                qs = qs.filter(tags__id=t)
            return qs
        else:
            raise ValueError("Mode must be 'any' or 'all'.")

    def for_listing(self):
        """Load category and tags up front so the template doesn't run a query per product.

        select_related JOINs the category into the product query; prefetch_related fetches the
        tags of all listed products in one extra query. 2 queries total, however many rows.
        """
        return self.select_related("category").prefetch_related("tags")


class Product(models.Model):
    # Two products can share a name (e.g. the same item in two sizes), so no unique here;
    # sku is the unique business identifier.
    name = models.CharField(max_length=200)
    sku = models.CharField(max_length=100, unique=True)
    description = models.TextField()
    price = models.DecimalField(decimal_places=2, max_digits=10)
    # Use PROTECT as deleting a category must not silently delete its products.
    category = models.ForeignKey(Category, on_delete=models.PROTECT, related_name="products")
    tags = models.ManyToManyField(Tag, blank=True, related_name="products")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    #  as_manager() generates a Manager class and copies QuerySet's public methods onto it
    objects = ProductQuerySet.as_manager()

    class Meta:
        ordering = ["name"]
        constraints = [
            models.CheckConstraint(condition=Q(price__gte=0), name="product_price_non_negative")
        ]

    def __str__(self):
        return self.name
