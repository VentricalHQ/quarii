"""Recipes: suggest, run, health, self-healing. Mock transports and HTML fixtures only (no network)."""

from __future__ import annotations

import copy

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from quarri import recipes
from quarri.fetcher import Fetcher
from quarri.main import app
from quarri.recipes import (
    Recipe,
    check_selector,
    dominant,
    family,
    heal_recipe,
    is_stable_class,
    kind_of,
    suggest_recipe,
)

from . import recipe_fixtures as F

URL = "https://shop.test/shop"


class Site:
    """A mock site: path (with query) -> html. Records every request."""

    def __init__(self, pages: dict[str, str], robots: str | None = None, content_type: str = "text/html"):
        self.pages, self.robots, self.content_type = pages, robots, content_type
        self.hits: list[str] = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        path = req.url.path + (f"?{req.url.query.decode()}" if req.url.query else "")
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text=self.robots) if self.robots is not None else httpx.Response(404)
        self.hits.append(path)
        if path in self.pages:
            return httpx.Response(200, text=self.pages[path], headers={"content-type": self.content_type})
        return httpx.Response(404)


@pytest.fixture
def api():
    recipes._CACHE.clear()
    c = TestClient(app)
    c.__enter__()

    def use(site: Site) -> TestClient:
        c.app.state.fetcher = Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(site)), min_interval=0)
        return c

    yield use
    c.__exit__(None, None, None)


def suggested(html: str = F.before()) -> Recipe:
    return Recipe.model_validate(suggest_recipe(html, URL)["recipe"])


def rd(r: Recipe) -> dict:
    return r.model_dump()


# ---- selector and model safety -----------------------------------------------------------------
def test_stable_vs_volatile_classes():
    for ok in ("product-card", "price", "card__title", "productCard", "item_name", "tile--big"):
        assert is_stable_class(ok), ok
    for bad in ("css-1x2y3z", "_a1b2c", "sc-bdfBwQ", "jsx-123456", "mt-4", "text-sm", "col-md-6", "md:flex",
                "flex", "a1b2c3d4", "w-[10px]", "Mui-selected1", "x"):
        # "x" is stable-looking but tiny; only the others must be rejected
        if bad != "x":
            assert not is_stable_class(bad), bad


def test_value_kinds():
    assert kind_of("$19.99") == "price" and kind_of("19.99 EUR") == "price"
    assert kind_of("1,234") == "number" and kind_of("42%") == "number"
    assert kind_of("Jan 5, 2024") == "date" and kind_of("2024-01-05") == "date" and kind_of("5 March 2024") == "date"
    assert kind_of("https://x.com/a") == "url" and kind_of("/a/b") == "url"
    assert kind_of("") == "empty" and kind_of("Blue Widget") == "text:short"
    assert family("price") == family("number") == "numeric" and family("text:long") == "text"
    assert dominant(["$1", "$2", "n/a"])[0] == "price"


@pytest.mark.parametrize("bad", ["", "   ", "a" * 301, "div\x00x", "div[", "div,,p", ":::", "div >", "a:scope",
                                 ",".join(["a"] * 12), " ".join(["div"] * 40)])
def test_hostile_selectors_rejected(bad):
    with pytest.raises(ValueError):
        check_selector(bad)


def test_good_selectors_pass():
    for ok in ("div.a > span", 'a[href^="/p/"]', "li:nth-of-type(2) > a", "[itemprop=price]", "h3 a"):
        assert check_selector(ok) == ok.strip()


def test_recipe_caps_and_validation():
    field = {"name": "t", "selector": "h1"}
    base = {"name": "r", "mode": "single", "fields": [field]}
    assert Recipe.model_validate(base)
    with pytest.raises(ValidationError):
        Recipe.model_validate({**base, "fields": [{"name": f"f{i}", "selector": "h1"} for i in range(31)]})
    Recipe.model_validate({**base, "fields": [{"name": f"f{i}", "selector": "h1"} for i in range(30)]})
    for key, val in (("max_pages", 11), ("max_pages", 0), ("max_items", 1001), ("max_items", 0), ("version", 2)):
        with pytest.raises(ValidationError):
            Recipe.model_validate({**base, key: val})
    with pytest.raises(ValidationError):
        Recipe.model_validate({**base, "mode": "list"})  # list needs an item selector
    with pytest.raises(ValidationError):
        Recipe.model_validate({**base, "fields": [field, field]})  # duplicate names
    with pytest.raises(ValidationError):
        Recipe.model_validate({**base, "fields": [{**field, "selector": "x" * 400}]})
    with pytest.raises(ValidationError):
        Recipe.model_validate({**base, "fields": [{**field, "extract": "onclick"}]})
    with pytest.raises(ValidationError):
        Recipe.model_validate({**base, "next": "a["})


# ---- suggest ----------------------------------------------------------------------------------
def test_suggest_finds_items_and_fields():
    out = suggest_recipe(F.before(), URL)
    r = Recipe.model_validate(out["recipe"])
    assert r.mode == "list" and r.item == "li.product-card"  # not the nav or footer lists
    by = {f.name: f for f in r.fields}
    assert set(by) == {"title", "link", "image", "date", "price", "stock"}
    assert by["title"].required and by["title"].selector == "h3.product-title > a"
    assert by["price"].selector == "span.price" and by["price"].fingerprint.pattern == "price"
    assert by["link"].extract == "href" and by["image"].extract == "src" and by["date"].extract == "attr:datetime"
    assert all(f.baseline_fill == 1.0 for f in r.fields)
    assert by["price"].examples[0].startswith("$") and r.baseline_items == 6
    assert r.next == "li.next > a"
    assert out["candidates"][0]["selector"] == "li.product-card" and out["candidates"][0]["count"] == 6


def test_suggest_repeated_wrapped_items_and_hashed_classes_ignored():
    r = suggested(F.renamed())
    assert r.item == "li.item-tile"  # hashed css-1x2y3z is never used
    assert not any("css-" in f.selector or "_a1b2c" in f.selector for f in r.fields)


def test_suggest_single_page_mode():
    html = ('<html><head><title>One</title><meta name="description" content="A page"></head><body>'
            '<h1>The Thing</h1><span class="price-tag">$5.00</span><p>text</p></body></html>')
    r = Recipe.model_validate(suggest_recipe(html, URL)["recipe"])
    assert r.mode == "single" and r.item is None
    assert {f.name for f in r.fields} >= {"title", "description"}


def test_suggest_nothing_to_find():
    with pytest.raises(ValueError):
        suggest_recipe("<html><body><div>hi</div></body></html>", URL)


def test_suggest_api_includes_preview(api):
    c = api(Site({"/shop": F.before()}))
    body = c.post("/api/recipes/suggest", json={"url": URL}).json()
    assert len(body["preview"]["rows"]) == 6 and body["preview"]["health"]["healthy"]
    assert body["preview"]["rows"][0]["title"] == "Blue Widget"
    assert body["preview"]["rows"][0]["link"] == "https://shop.test/p/0"
    # an explicit item container can be pinned
    pinned = c.post("/api/recipes/suggest", json={"url": URL, "item": "h3.product-title"}).json()
    assert pinned["recipe"]["item"] == "h3.product-title"


# ---- run and health ---------------------------------------------------------------------------
def test_run_healthy(api):
    r = suggested()
    c = api(Site({"/shop": F.before()}))
    out = c.post("/api/recipes/run", json={"recipe": rd(r)}).json()
    assert out["health"]["healthy"] and out["item_count"] == 6 and len(out["rows"]) == 6
    price = next(f for f in out["health"]["fields"] if f["name"] == "price")
    assert price["fill_rate"] == 1.0 and price["pattern"] == "price" and price["pattern_ok"]
    assert out["baseline"]["fields"]["price"]["examples"]  # only last-good examples, not the rows
    assert "rows" not in out["baseline"]


def test_run_item_selector_matches_nothing_is_unhealthy(api):
    r = suggested()
    c = api(Site({"/shop": F.renamed()}))
    out = c.post("/api/recipes/run", json={"recipe": rd(r)}).json()
    h = out["health"]
    assert not h["healthy"] and h["items"] == 0 and any("matches 0" in x for x in h["reasons"])
    assert "baseline" not in out


def test_run_required_field_collapse_is_unhealthy(api):
    r = suggested()
    page = F.before().replace('<h3 class="product-title"><a href="/p/3">Yellow Doohickey</a></h3>', "")
    page = page.replace('<h3 class="product-title"><a href="/p/4">Purple Thingamajig</a></h3>', "")
    page = page.replace('<h3 class="product-title"><a href="/p/5">Orange Contraption</a></h3>', "")
    page = page.replace('<h3 class="product-title"><a href="/p/2">Green Gizmo</a></h3>', "")
    c = api(Site({"/shop": page}))
    out = c.post("/api/recipes/run", json={"recipe": rd(r)}).json()
    title = next(f for f in out["health"]["fields"] if f["name"] == "title")
    assert title["status"] == "collapsed" and title["fill_rate"] < 0.5
    assert not out["health"]["healthy"]


def test_run_field_that_used_to_be_filled_going_empty_is_unhealthy(api):
    r = suggested()
    page = F.before().replace("Low stock", "").replace("In stock", "").replace("Sold out", "")
    c = api(Site({"/shop": page}))
    out = c.post("/api/recipes/run", json={"recipe": rd(r)}).json()
    stock = next(f for f in out["health"]["fields"] if f["name"] == "stock")
    assert stock["status"] in ("empty", "collapsed")
    assert not out["health"]["healthy"]  # it used to be filled, so its loss counts


def test_run_pattern_change_is_unhealthy(api):
    r = suggested()
    page = F.before()
    for p in F.PRICES:
        page = page.replace(f"${p}", "Contact us")
    c = api(Site({"/shop": page}))
    out = c.post("/api/recipes/run", json={"recipe": rd(r)}).json()
    price = next(f for f in out["health"]["fields"] if f["name"] == "price")
    assert price["status"] == "pattern_changed" and not price["pattern_ok"]
    assert not out["health"]["healthy"] and any("price" in x for x in out["health"]["reasons"])


def test_run_single_mode(api):
    html = ('<html><body><h1>The Thing</h1><span class="sku">AB-1</span>'
            '<img src="/a.png"><a class="more" href="/more">more</a></body></html>')
    rec = {"name": "one", "mode": "single", "url": URL, "fields": [
        {"name": "title", "selector": "h1", "required": True},
        {"name": "sku", "selector": "span.sku"},
        {"name": "img", "selector": "img", "extract": "src"},
        {"name": "more", "selector": "a.more", "extract": "href"},
        {"name": "missing", "selector": "p.nope", "required": True}]}
    out = api(Site({"/shop": html})).post("/api/recipes/run", json={"recipe": rec}).json()
    assert out["rows"] == [{"title": "The Thing", "sku": "AB-1", "img": "https://shop.test/a.png",
                            "more": "https://shop.test/more", "missing": None}]
    assert not out["health"]["healthy"]  # a required field is not found


def test_multiple_values_and_unsafe_urls_dropped(api):
    html = ('<html><body><ul><li class="q"><span class="t">One one one one</span><a class="tag" href="/a">x</a>'
            '<a class="tag" href="javascript:alert(1)">y</a><a class="tag" href="/b">z</a></li>'
            '<li class="q"><span class="t">Two two two two</span></li></ul></body></html>')
    rec = {"name": "q", "mode": "list", "item": "li.q", "url": URL, "fields": [
        {"name": "text", "selector": "span.t"}, {"name": "tags", "selector": "a.tag", "extract": "href", "multiple": True}]}
    out = api(Site({"/shop": html})).post("/api/recipes/run", json={"recipe": rec}).json()
    assert out["rows"][0]["tags"] == ["https://shop.test/a", "https://shop.test/b"]  # javascript: dropped
    assert out["rows"][1]["tags"] == []


def test_pagination_numbered_pattern_respects_limit(api):
    r = suggested()
    r.url = "https://shop.test/shop?page={page}"
    site = Site({"/shop?page=1": F.before(), "/shop?page=2": F.page2(), "/shop?page=3": F.page2(), "/shop?page=4": F.page2()})
    c = api(site)
    out = c.post("/api/recipes/run", json={"recipe": rd(r), "max_pages": 3}).json()
    assert len(out["pages"]) == 3 and len(out["rows"]) == 18
    assert site.hits == ["/shop?page=1", "/shop?page=2", "/shop?page=3"]  # never a 4th request
    assert c.post("/api/recipes/run", json={"recipe": rd(r), "max_pages": 11}).status_code == 422


def test_pagination_stops_at_empty_page_and_follows_next(api):
    r = suggested()  # next = li.next > a, which points at /shop?page=2
    site = Site({"/shop": F.before(), "/shop?page=2": F.page2().replace("</main>", '<ul class="pager"></ul></main>')})
    out = api(site).post("/api/recipes/run", json={"recipe": rd(r), "max_pages": 5}).json()
    assert len(out["pages"]) == 2 and len(out["rows"]) == 12
    assert out["rows"][6]["title"] == "Blue Widget Two"


def test_next_link_to_another_host_is_not_followed(api):
    r = suggested()
    page = F.before().replace('href="/shop?page=2"', 'href="https://other.test/shop?page=2"')
    site = Site({"/shop": page})
    out = api(site).post("/api/recipes/run", json={"recipe": rd(r), "max_pages": 5}).json()
    assert len(out["pages"]) == 1 and site.hits == ["/shop"]


def test_next_link_loop_is_broken(api):
    r = suggested()
    page = F.before().replace('href="/shop?page=2"', 'href="/shop"')
    site = Site({"/shop": page})
    out = api(site).post("/api/recipes/run", json={"recipe": rd(r), "max_pages": 5}).json()
    assert len(out["pages"]) == 1


def test_max_items_cap(api):
    r = suggested()
    r.max_items = 4
    out = api(Site({"/shop": F.before()})).post("/api/recipes/run", json={"recipe": rd(r)}).json()
    assert len(out["rows"]) == 4 and out["item_count"] == 6
    assert any("limit of 4" in w for w in out["warnings"])


def test_run_enforces_ssrf_guard(api):
    r = suggested()
    site = Site({"/shop": F.before()})
    c = api(site)
    for bad in ("http://127.0.0.1/shop", "http://169.254.169.254/latest", "http://localhost/x", "file:///etc/passwd",
                "http://10.0.0.5/"):
        resp = c.post("/api/recipes/run", json={"recipe": rd(r), "url": bad})
        assert resp.status_code == 400, bad
    assert c.post("/api/recipes/suggest", json={"url": "http://192.168.1.1/"}).status_code == 400
    assert c.post("/api/recipes/heal", json={"recipe": rd(r), "url": "http://[::1]/"}).status_code == 400
    assert site.hits == []  # nothing was requested


def test_run_enforces_robots(api):
    r = suggested()
    site = Site({"/shop": F.before()}, robots="User-agent: *\nDisallow: /shop")
    c = api(site)
    for path, body in (("run", {"recipe": rd(r)}), ("suggest", {"url": URL}), ("heal", {"recipe": rd(r)})):
        resp = c.post(f"/api/recipes/{path}", json=body)
        assert resp.status_code == 403 and "robots" in resp.json()["detail"], path
    assert site.hits == []


def test_run_size_cap_truncates_and_warns(api):
    r = suggested()
    huge = F.before() + "<!--" + "x" * (recipes.MAX_BYTES + 1000) + "-->"
    out = api(Site({"/shop": huge})).post("/api/recipes/run", json={"recipe": rd(r)}).json()
    assert out["truncated"] and any("size limit" in w for w in out["warnings"])
    assert len(out["rows"]) == 6


def test_run_rejects_non_html_and_http_errors(api):
    r = suggested()
    c = api(Site({"/shop": '{"a": 1}'}, content_type="application/json"))
    assert c.post("/api/recipes/run", json={"recipe": rd(r)}).status_code == 502
    c = api(Site({}))
    assert c.post("/api/recipes/run", json={"recipe": rd(r)}).status_code == 502  # 404


def test_run_rejects_hostile_recipe_selectors(api):
    r = rd(suggested())
    c = api(Site({"/shop": F.before()}))
    for patch in ({"item": "li["}, {"next": "a" * 400}):
        assert c.post("/api/recipes/run", json={"recipe": {**r, **patch}}).status_code == 422
    bad = copy.deepcopy(r)
    bad["fields"][0]["selector"] = "div\x00"
    assert c.post("/api/recipes/run", json={"recipe": bad}).status_code == 422


def test_run_reports_bot_check_not_layout_change(api):
    r = suggested()
    page = "<html><head><title>Just a moment...</title></head><body>Checking your browser before accessing</body></html>"
    out = api(Site({"/shop": page})).post("/api/recipes/run", json={"recipe": rd(r)}).json()
    assert any("bot check" in w.lower() for w in out["warnings"])


def test_preview_reuses_a_just_fetched_page(api):
    r = suggested()
    site = Site({"/shop": F.before()})
    c = api(site)
    c.post("/api/recipes/suggest", json={"url": URL})
    c.post("/api/recipes/run", json={"recipe": rd(r), "url": URL, "preview": True})
    c.post("/api/recipes/run", json={"recipe": rd(r), "url": URL, "preview": True})
    assert site.hits == ["/shop"]  # one request for the suggest and two previews
    c.post("/api/recipes/run", json={"recipe": rd(r), "url": URL})  # a real run always fetches
    assert site.hits == ["/shop", "/shop"]


# ---- healing ----------------------------------------------------------------------------------
def heal(page: str, r: Recipe | None = None) -> dict:
    return heal_recipe(page, URL, r or suggested())


def by_field(res: dict) -> dict:
    return {c["field"]: c for c in res["changes"]}


def test_heal_healthy_recipe_changes_nothing():
    res = heal(F.before())
    assert res["status"] == "healthy" and res["changes"] == [] and res["proposed"] is None


def test_heal_classes_renamed_including_hashed():
    res = heal(F.renamed())
    assert res["status"] in ("healed", "needs_review")
    ch = by_field(res)
    assert ch["(items)"]["new"] == "li.item-tile"
    assert ch["price"]["new"] == "span.item-cost" and ch["price"]["confidence"] >= 0.75
    assert ch["title"]["new"] == "h3.item-name > a"
    assert ch["stock"]["new"] == "span.availability"
    assert all("css-" not in (c["new"] or "") and "_a1b2c" not in (c["new"] or "") for c in res["changes"])
    assert res["health_after"]["healthy"] and len(res["sample_rows"]) == 5
    assert res["sample_rows"][0]["price"] == "$19.99" and res["sample_rows"][0]["title"] == "Blue Widget"
    # before/after is explicit and the original recipe object is untouched
    assert ch["price"]["old"] == "span.price" and ch["price"]["old_examples"]


def test_heal_wrapper_divs_added():
    res = heal(F.wrapped())
    ch = by_field(res)
    assert res["status"] in ("healed", "needs_review")
    assert ch["(items)"]["new"] in ("article.card", "div.col")
    assert ch["price"]["new"] == "span.card__price" and ch["stock"]["new"] == "span.card__stock"
    assert res["health_after"]["healthy"]
    assert [r["title"] for r in res["sample_rows"]][:2] == ["Blue Widget", "Red Gadget"]


def test_heal_reordered_fields_with_renamed_classes_and_decoy_price():
    res = heal(F.redesign())
    ch = by_field(res)
    assert ch["price"]["new"] == "span.tile__price"  # not the decoy "was $99.00"
    assert ch["stock"]["new"] == "span.tile__stock"
    assert ch["title"]["new"] == "h3.tile__name > a"
    assert ch["image"]["new"].endswith("img")
    row = res["sample_rows"][0]
    assert row["price"] == "$19.99" and row["stock"] == "In stock" and row["title"] == "Blue Widget"
    assert res["health_after"]["healthy"]


def test_heal_works_when_content_changed_too():
    page = F.redesign()
    for a, b in (("Widget", "Item"), ("Gadget", "Thing"), ("19.99", "11.49"), ("5.50", "8.75")):
        page = page.replace(a, b)
    res = heal(page)
    ch = by_field(res)
    assert ch["price"]["new"] == "span.tile__price" and ch["title"]["new"] == "h3.tile__name > a"
    assert res["sample_rows"][0]["price"] == "$11.49"
    assert res["status"] == "needs_review"  # the whole container changed shape, so the user must look
    assert ch["(items)"]["needs_review"]


def test_heal_low_confidence_is_flagged_for_review_and_threshold_is_documented():
    res = heal(F.redesign())
    assert res["thresholds"] == {"needs_review_below": recipes.REVIEW_THRESHOLD, "give_up_below": recipes.GIVE_UP}
    assert recipes.REVIEW_THRESHOLD == 0.75
    for c in res["changes"]:
        assert c["needs_review"] == (c["confidence"] < recipes.REVIEW_THRESHOLD or c["status"] == "not_found")


def test_heal_gives_up_when_content_is_gone():
    res = heal(F.no_prices())
    ch = by_field(res)
    assert res["status"] == "partial"
    assert ch["price"]["status"] == "not_found" and ch["price"]["new"] is None and ch["price"]["needs_review"]
    assert "price" in res["message"] and "removed" in res["message"]
    assert ch["title"]["status"] == "healed"
    # the proposal does not invent a price selector
    prop = {f["name"]: f for f in res["proposed"]["fields"]}
    assert prop["price"]["selector"] == "span.price"


def test_heal_gives_up_when_the_list_is_gone():
    res = heal(F.article())
    assert res["status"] == "gave_up" and res["proposed"] is None and res["changes"] == []
    assert "Nothing was changed" in res["message"]


def test_heal_does_not_pretend_a_numeric_field_exists_in_text_only_items():
    page = F.before().replace('<span class="price">', '<span class="blurb">')
    for p in F.PRICES:
        page = page.replace(f"${p}", "see in shop")
    r = suggested()
    res = heal_recipe(page, URL, r)
    ch = by_field(res)
    assert ch["price"]["status"] == "not_found"


def test_heal_proposal_records_history_and_new_fingerprints():
    res = heal(F.renamed())
    prop = Recipe.model_validate(res["proposed"])
    assert {h.field for h in prop.history} >= {"price", "title", "(items)"}
    h = next(x for x in prop.history if x.field == "price")
    assert (h.old, h.new) == ("span.price", "span.item-cost") and 0 < h.confidence <= 1 and h.at.endswith("Z")
    price = next(f for f in prop.fields if f.name == "price")
    assert price.fingerprint.classes == ["item-cost"] and price.fingerprint.pattern == "price"
    assert prop.item == "li.item-tile"


def test_heal_blocked_on_bot_check_page():
    page = "<html><head><title>Just a moment...</title></head><body>Checking your browser</body></html>"
    res = heal(page)
    assert res["status"] == "blocked" and res["proposed"] is None


def test_heal_api_end_to_end_then_run_with_proposal(api):
    r = suggested()
    c = api(Site({"/shop": F.wrapped()}))
    res = c.post("/api/recipes/heal", json={"recipe": rd(r), "url": URL}).json()
    assert res["proposed"]
    out = c.post("/api/recipes/run", json={"recipe": res["proposed"]}).json()
    assert out["health"]["healthy"] and len(out["rows"]) == 6
    # the old recipe still fails: healing never overwrites it
    assert not c.post("/api/recipes/run", json={"recipe": rd(r)}).json()["health"]["healthy"]


def test_heal_api_uses_recipe_url_and_requires_one(api):
    r = suggested()
    r.url = ""
    c = api(Site({"/shop": F.renamed()}))
    assert c.post("/api/recipes/heal", json={"recipe": rd(r)}).status_code == 400


def test_old_recipe_without_fingerprints_still_heals_by_examples():
    r = suggested()
    for f in r.fields:
        f.fingerprint = None
    r.item_fingerprint = None
    res = heal_recipe(F.renamed(), URL, r)
    ch = by_field(res)
    assert ch["price"]["new"] == "span.item-cost" and ch["title"]["new"] == "h3.item-name > a"


QUOTES = "".join(
    f'<div class="quote"><span class="text">“Quote number {i} is about something wise.”</span>'
    f'<span>by <small class="author">Author {i}</small><a href="/author/{i}">(about)</a></span>'
    f'<div class="tags"><a class="tag" href="/tag/a{i}">a{i}</a><a class="tag" href="/tag/b{i}">b{i}</a></div></div>'
    for i in range(5)
)


def test_suggest_quote_like_markup_groups_repeated_tags_and_uses_longest_text_as_title():
    html = f"<html><head><title>Quotes</title></head><body><main>{QUOTES}</main></body></html>"
    r = Recipe.model_validate(suggest_recipe(html, URL)["recipe"])
    by = {f.name: f for f in r.fields}
    assert r.item == "div.quote"
    assert by["title"].selector == "span.text"  # no heading: the longest text wins, not a tag link
    tags = by["tags"]
    assert tags.multiple and tags.selector == "a.tag" and len(tags.examples) >= 1
    assert by["author"].selector == "small.author"
