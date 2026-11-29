# Product Catalog — Django Take-Home

A Django project that models **products**, **categories** and **tags**. It has an HTML page
where you can search products by name and description and filter them by category and tags.
All the filters can be used together.

## Tech stack

- Python 3.12+ (developed on 3.14), Django 5.2 LTS
- SQLite by default; PostgreSQL via `DATABASE_URL` or Docker Compose
- Django templates (no front-end framework, no build step)
- pytest + pytest-django, ruff, GitHub Actions CI (lint, plus tests on both SQLite and PostgreSQL)

## Quick start (venv + SQLite)

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
cp .env.example .env                                   # Windows: copy .env.example .env
python manage.py migrate && python manage.py loaddata sample_data
python manage.py runserver
```

- Search page: http://127.0.0.1:8000/
- Admin: http://127.0.0.1:8000/admin/. Run `python manage.py createsuperuser` first.

The sample data (6 categories, 12 tags and 26 electrical, plumbing and HVAC products) was
entered through the **Django admin** and then exported, so reviewers can load it with one
command:

```bash
python manage.py dumpdata catalog --indent 2 > catalog/fixtures/sample_data.json
```

The export covers only the `catalog` app, so the fixture contains no users or password hashes.
`test_fixtures.py` checks that it loads and meets the assignment's minimums (5 categories,
10 tags, 20 products).

## Quick start (Docker + PostgreSQL)

```bash
docker compose up --build
```

The web container waits for Postgres's health check, then runs `migrate` on startup. This
terminal stays attached to the logs. Once it prints `Starting development server`, open a
**second terminal** in the project folder and load the sample data:

```bash
docker compose exec web python manage.py loaddata sample_data
docker compose exec web python manage.py createsuperuser    # optional, for the admin
```

- Search page: http://localhost:8000/. The `0.0.0.0:8000` in the logs is the address the
  server listens on inside the container, not a URL you can open in a browser.
- Admin: http://localhost:8000/admin/

The data is kept in the `pgdata` volume, so it survives `docker compose down` and `up`. To
start from an empty database, run `docker compose down -v`. Running `loaddata` again is safe:
the fixture includes primary keys, so it overwrites the same rows instead of duplicating them.

Verified locally on Windows 11 with Docker Desktop. CI also runs the full test suite against
PostgreSQL 17 on every push.

## Running tests and linting

```bash
pytest                                     # 86 tests
ruff check . && ruff format --check .
```

| File | What it covers |
|---|---|
| `test_models.py` | Constraints: case-insensitive unique names (DB and `full_clean`), unique SKU, price >= 0, PROTECT on category delete, deleting a tag keeps its products |
| `test_querysets.py` | Every search/filter method, including empty/None input, duplicate rows, AND vs OR, LIKE-wildcard escaping, chaining, and the N+1 query-count guard |
| `test_views.py` | URL params → form → results; invalid input; pagination keeping the filters; HTML escaping; constant page query count |
| `test_admin.py` | Admin pages render, product counts are correct, no N+1 queries |
| `test_fixtures.py` | The sample data loads and meets minimum sizes |

CI (`.github/workflows/ci.yml`) runs ruff and `makemigrations --check`, then the test suite on
both SQLite and PostgreSQL. Query behaviour can differ between the two backends, so both are
tested.

## How a search request flows

```
GET /?q=copper+wire&category=1&category=3&tags=2&tag_mode=any
 → catalog/urls.py           ""  → ProductListView
 → ProductListView.get_queryset()
     → ProductFilterForm(request.GET).is_valid()     strings → validated values; unknown ids rejected
     → Product.objects
           .search("copper wire")                    each word in name OR description; words ANDed
           .in_categories([1, 3])                    category_id IN (1, 3)
           .with_tags([2], mode="any")               any / all of the tags
           .for_listing()                            JOIN category + prefetch tags
 → ListView paginates (10 per page) → product_list.html renders the page
```

The SQL for the search part looks like this:

```sql
WHERE (name LIKE '%copper%' OR description LIKE '%copper%')
  AND (name LIKE '%wire%'   OR description LIKE '%wire%')
  AND category_id IN (1, 3)
  AND product_tags.tag_id IN (2)
```

QuerySets are lazy, so nothing runs against the database until the paginator counts the
results and the template loops over the page.

## Design decisions

### Where the logic lives
- **The query logic is in a custom `ProductQuerySet`** (`catalog/models.py`). It's exposed as
  `Product.objects` through `ProductQuerySet.as_manager()`. Every method returns a new QuerySet,
  so they chain in any order, and each one can be tested on its own without HTTP.
- **`ProductFilterForm` handles validation.** It turns query-string text into typed values and
  rejects ids that don't exist.
- **The view is a thin `ListView`.** It overrides only `get_queryset()` (form → QuerySet methods)
  and `get_context_data()` (passes the form to the template). `ListView` provides pagination
  and template rendering.

### Search
- The query is split on whitespace with `str.split()`, which also drops repeated, leading and
  trailing spaces.
- **Every word must match (AND across words).** A word can match in the name **or** the
  description, built with `Q(...) | Q(...)`.
- Matching uses `icontains`: case-insensitive and substring-based. Django escapes `%` and `_` in
  the user's text, so they're matched literally (there's a test for this).
- A blank, whitespace-only or missing query means no filter.

### Categories
- **Multi-select, matching any of the selected categories:** `category_id IN (...)`.
- Selecting none means no filter.

### Tags
- **Multi-select with an "any" / "all" toggle.** The default is "any".
- **Tags are filtered by primary key, not by name.** The form renders checkboxes from the `Tag`
  table (the label is the name, the submitted value is the pk). Using pks means:
  - URLs keep working when a tag is renamed.
  - Matching is exact. `name__in` would be case-sensitive even though tag names are unique
    case-insensitively.
  - The form rejects ids that don't exist.
  - `tag_id IN (...)` is answered from the join table without an extra JOIN.
- **"Any"** is `filter(tags__id__in=ids).distinct()`.
  - The many-to-many JOIN yields one row per matching (product, tag) pair, so a product with
    two of the selected tags would appear twice.
  - `.distinct()` collapses those rows. On the sample data, selecting Copper + Brass gives
    10 rows for 9 products without it.
- **"All"** chains one `.filter(tags__id=t)` per tag.
  - Each `.filter()` on a multi-valued relation gets its **own** JOIN, so each tag is checked
    against a different join-table row.
  - Putting all the conditions inside a *single* `filter()` would require one row to hold
    several tag ids at once, which can never match.
  - No `.distinct()` is needed: each JOIN is pinned to one tag, and a (product, tag) pair is
    unique.
  - The alternative is `annotate(Count("tags", distinct=True)).filter(n=len(ids))`, a single
    JOIN with `GROUP BY ... HAVING`. I chose chained filters because they're simpler, they
    combine cleanly with other filters and annotations, and users pick only a handful of tags.
    The cost is N joins for N tags (see "With more time").
- **Error handling differs between two cases:**
  - An **invalid `mode` raises `ValueError`.** The input is ambiguous, so it fails loudly.
  - **Duplicate tag ids are not deduplicated** in the QuerySet. They're unambiguous ("has 14 and
    has 14" is just "has 14"), the form already normalises them, and the result is correct
    either way, at the cost of one redundant JOIN. A test pins this down.

### Query efficiency (N+1)
- `for_listing()` uses `select_related("category")` (a JOIN) and `prefetch_related("tags")` (one
  extra query for the tags of every product on the page). The product list costs **2 queries
  however many rows are shown**. Without them, the 26 sample products take 53 queries.
- An unfiltered page costs 5 queries in total:
  1. the paginator's COUNT
  2. products + category
  3. tags
  4. the category checkbox choices
  5. the tag checkbox choices
- Each selected multi-select filter adds one query, for the form's id validation.
- Tests assert that the query count stays the same as the number of products grows, both for
  the QuerySet and for the whole page.
- The admin list pages use the same approach: product counts come from one `annotate(Count)`
  query rather than one COUNT per row.

### The search page
- **Invalid input shows the form errors and no results**, rather than quietly dropping the bad
  filter and showing everything. Examples: a deleted tag id from an old bookmark, `?tags=abc`,
  or an unknown `tag_mode`.
- **The view fills in the default `tag_mode=any`** when the parameter is missing (on a first
  visit, or from a `?page=2` link). A parameter that is present but blank is an error.
- **10 per page.** Page links use `{% querystring %}` (Django 5.1+), so the filters are kept
  when changing pages. A page number that doesn't exist returns 404, which is `ListView`'s
  default.
- Product text is autoescaped by the template engine. A test covers a `<script>` product name.

### Models
- **Category and tag names are unique case-insensitively:** a `UniqueConstraint(Lower("name"))`
  at the database level, so "Copper" and "copper" can't both exist.
- **SKU is unique. Product names are not**, since the same item can come in several sizes.
- `price` is a `DecimalField` with a `CheckConstraint` (`price >= 0`).
- `Product.category` uses `on_delete=PROTECT`, so deleting a category can't silently delete its
  products.

### Database
- **SQLite is the default**, so a reviewer can run the project with no setup.
- **PostgreSQL** is used when `DATABASE_URL` is set: via `.env`, through Docker Compose, or in
  CI. Settings come from environment variables (django-environ), and `SECRET_KEY` has no
  default, so the app fails loudly instead of running with a well-known key.

## Search performance: one LIKE per word

This is the main known limitation, and the first thing I'd improve.

**What the query does now.** Each search word becomes `(name LIKE '%word%' OR description LIKE
'%word%')`, and the words are ANDed together. On PostgreSQL, Django's `icontains` compiles to
`UPPER(name::text) LIKE UPPER('%word%')`.

**Why it's slow at scale:**
- **The leading wildcard defeats B-tree indexes.** An index on `name` can answer `LIKE 'cop%'`
  (prefix) but not `LIKE '%cop%'`. Every search therefore reads every row, a **full table scan**.
  On top of that, it applies `UPPER()` to the name and the full description of each row.
- **Cost grows with rows × words × text length.** Each extra word adds two more substring
  checks per row. Descriptions are `TextField`s, so the check scans the whole text.
- **It runs twice per page.** The paginator's `COUNT(*)` evaluates the same `WHERE` before the
  page of rows is fetched.
- **The OR across two columns** means even a per-column index couldn't be used as a single
  index lookup.
- **No relevance ranking.** Results are ordered by name, not by how well they match.

At this project's size (tens of products) the scan costs nothing noticeable, and plain
`icontains` is the most portable choice: it behaves the same on SQLite and PostgreSQL. On a
catalog with hundreds of thousands of products it becomes the bottleneck.

**How I'd improve it**, from smallest change to largest:

1. **A trigram index (`pg_trgm`) on PostgreSQL: same behaviour, indexed.**
   - Enable the extension with a `TrigramExtension()` migration and add
     `GinIndex(fields=["name"], opclasses=["gin_trgm_ops"])` (plus one on `description`).
     `GinIndex(fields=["name"], opclasses=["gin_trgm_ops"])` (plus one on `description`).
   - PostgreSQL can then answer `ILIKE '%word%'` from the index instead of scanning every row.
   - The `search()` code and its tests stay the same, and substring matching ("recep" →
     "Receptacle") is kept.
   - Trade-off: the indexes are PostgreSQL-only and add some write and storage cost. SQLite
     would keep scanning, which is acceptable for local development.
2. **PostgreSQL full-text search: better search, but different behaviour.**
   - Store a weighted `SearchVector("name", weight="A") + SearchVector("description",
     weight="B")` in a `GeneratedField` or `SearchVectorField`, with a GIN index.
   - Query it with `SearchQuery(q, search_type="websearch")` and order by `SearchRank`.
   - Gains: indexed lookups, stemming ("pipes" matches "pipe"), stop-word handling, and results
     ranked by relevance with name matches weighted above description matches.
   - Trade-off: matching becomes whole-word, so "recep" would no longer find "Receptacle".
     That's a product decision, not just a technical one, and the tests that pin substring
     matching would change.
3. **A dedicated search engine** (Elasticsearch, OpenSearch, Meilisearch, Typesense) If we needed more 
     advanced search features such as typos or synonyms. This of course overkill for this assignment and adds system 
     complexity as a tradeoff, but can significantly speed up complex text queries. 

These smaller measures help whichever option is used:
- Cap the number of search words. The form already caps the query at 200 characters.
- Ignore very short words, which match almost everything.
- Use a cheaper count for very large result sets.

## Assumptions

Where the spec was open to interpretation, I assumed:
- **The search covers both name and description.** Every word has to match, and a word can
  match in either field.
- **Matching is case-insensitive and substring-based, not whole-word:** "recep" matches
  "Receptacle". A test pins this down.
- **Filters combine with AND:** search AND categories AND tags. Within categories the match is
  any; within tags it's any or all, chosen by the user (default any).
- **Leaving a filter empty means no filter** rather than "match nothing".
- **Prices are in a single currency** and displayed with `$`.
- **The page is read-only and public.** Products are managed through the Django admin, so no
  login is needed to search.

## With more time I would…

- **Speed up search** with a `pg_trgm` index or PostgreSQL full-text search (see
  [Search performance](#search-performance-one-like-per-word)).
- **Use the `Count` / `HAVING` approach for "all" tags** if this project scaled to many tags: one JOIN
  instead of N.
  `SELECT ... FROM catalog_product
  INNER JOIN catalog_product_tags ON product.id = catalog_product_tags.product_id
  WHERE catalog_product_tags.tag_id IN (25, 14, 20)
  GROUP BY catalog_product.id, ...
  HAVING COUNT(DISTINCT catalog_product_tags.tag_id) = 3`
- **Add a read-only DRF endpoint** (`/api/products/`) that reuses the same `ProductQuerySet` and
  form validation.
- **Show facet counts** next to each category and tag filter ("Copper (6)").
- **Make it production-ready:**
  - gunicorn instead of `runserver`
  - `collectstatic` + WhiteNoise
  - `DEBUG=False` with security settings (HSTS, secure cookies)
  - a deployment (e.g. AWS)
- **Load the sample data automatically** in Docker Compose (for example, an entrypoint step
  that runs `loaddata` when the database is empty), so it's a single command.

## AI usage

I used Claude Code (Anthropic) as a pair programmer and reviewer throughout. I've reviewed every
line in this repository and can explain it.

- **Written by me** 
  - the models and their constraints, both design and code
  - the `in_categories`, `search`, `with_tags` and `for_listing` QuerySet methods.
  - all the model tests (`test_models.py`).
- **AI-written, at my request:**
  - scaffolding and boilerplate (Docker, CI, ruff/pytest config, the admin, `base.html`)
  - the search page: `catalog/forms.py`, `catalog/views.py`, `catalog/urls.py` and
    `product_list.html`
  - the QuerySet tests (`test_querysets.py`) and the view tests (`test_views.py`). These were
    checked by deliberately breaking the code (OR instead of AND, a missing `.distinct()`, a
    missing prefetch, and so on) to confirm each test fails when it should.
  - corrections to my spelling in docstrings and
    comments and readme, line-length fixes, and the first draft of this README
