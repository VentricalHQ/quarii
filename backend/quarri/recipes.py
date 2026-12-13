"""Recipes: saved, reusable extractions that repair themselves when a site's layout changes.

A recipe turns pages into rows with CSS selectors only (selectolax; page code is never executed).
`suggest` proposes one from a page, `run` applies it and reports per-field health, and `heal`
searches the NEW page for the best replacement selectors. Everything is deterministic: no LLM,
no randomness. Healing never overwrites anything; it returns a proposal with a confidence per field.

Fetching goes through the guarded Fetcher (SSRF guard, robots.txt, throttle, size caps).
"""

from __future__ import annotations

import re
import time
from collections import Counter, OrderedDict
from datetime import UTC, datetime
from difflib import SequenceMatcher
from typing import Annotated, Literal
from urllib.parse import urljoin, urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)
from selectolax.lexbor import LexborHTMLParser as HTMLParser

from .extract import extract
from .fetcher import Fetcher, FetchError
from .search import _in_chrome
from .strategy import CHALLENGE_WARNING, is_challenge, needs_browser

# ---- limits and thresholds ---------------------------------------------------------------------
MAX_FIELDS = 30
MAX_ITEMS = 1000
MAX_PAGES = 10
MAX_SELECTOR = 300
MAX_VALUE = 2000
MAX_MULTI = 50
MAX_HISTORY = 50
MAX_ELEMENTS = 30000  # elements examined per page when looking for structure
MAX_BYTES = 3 * 1024 * 1024  # page size cap for recipe runs
REVIEW_THRESHOLD = 0.75  # a repaired selector below this confidence is flagged "needs review"
GIVE_UP = 0.45  # below this, healing reports "not found" instead of guessing
COLLAPSE_RATIO = 0.5  # a required field is unhealthy when its fill rate falls below half the last good one
PREVIEW_TTL = 120.0
PREVIEW_ENTRIES = 4

Short = Annotated[str, StringConstraints(max_length=200)]
Tiny = Annotated[str, StringConstraints(max_length=80)]


# ---- selector safety ----------------------------------------------------------------------------
_PROBE = HTMLParser("<div></div>")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def check_selector(sel: str) -> str:
    """Validate a CSS selector from an untrusted recipe. Raises ValueError. Selectors are only ever
    evaluated by selectolax against parsed HTML, never executed or interpolated anywhere else."""
    s = (sel or "").strip()
    if not s:
        raise ValueError("empty selector")
    if len(s) > MAX_SELECTOR:
        raise ValueError(f"selector longer than {MAX_SELECTOR} characters")
    if _CONTROL.search(s):
        raise ValueError("selector contains control characters")
    if s.count(",") > 10 or len(re.findall(r"[\s>+~]+", s)) > 30 or s.count(":has(") > 2 or s.count(":not(") > 6:
        raise ValueError("selector is too complex")
    try:
        _PROBE.css(s)
    except Exception as exc:
        raise ValueError("not a valid CSS selector") from exc
    return s


# ---- the recipe model ---------------------------------------------------------------------------
class Fingerprint(BaseModel):
    model_config = ConfigDict(extra="ignore")
    tag: str = Field("", max_length=30)
    classes: list[Tiny] = Field(default_factory=list, max_length=12)  # stable classes only
    attrs: dict[Annotated[str, StringConstraints(max_length=40)], Tiny] = Field(default_factory=dict, max_length=8)
    ancestors: list[Tiny] = Field(default_factory=list, max_length=6)  # "tag.class.class", nearest first
    position: int = Field(0, ge=0, le=100000)
    siblings: int = Field(0, ge=0, le=100000)
    pattern: str = Field("", max_length=20)  # number | price | date | url | text:short|medium|long
    text: str = Field("", max_length=200)
    shape: dict[Annotated[str, StringConstraints(max_length=20)], int] = Field(default_factory=dict, max_length=40)


class RecipeField(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: str = Field(min_length=1, max_length=60)
    selector: str
    extract: str = Field("text", pattern=r"^(text|href|src|attr:[A-Za-z_][A-Za-z0-9_:.-]{0,40})$")
    multiple: bool = False
    required: bool = False
    examples: list[Short] = Field(default_factory=list, max_length=5)
    baseline_fill: float | None = Field(None, ge=0, le=1)
    fingerprint: Fingerprint | None = None

    @field_validator("selector")
    @classmethod
    def _selector(cls, v: str) -> str:
        return check_selector(v)

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if _CONTROL.search(v):
            raise ValueError("field name contains control characters")
        return v.strip() or "field"


class HistoryEntry(BaseModel):
    model_config = ConfigDict(extra="ignore")
    at: str = Field(max_length=40)
    field: str = Field(max_length=60)  # a field name, or "(items)" for the item container
    old: str = Field(max_length=MAX_SELECTOR)
    new: str = Field(max_length=MAX_SELECTOR)
    confidence: float = Field(ge=0, le=1)


class Recipe(BaseModel):
    model_config = ConfigDict(extra="ignore")
    version: int = Field(1, ge=1, le=1)
    name: str = Field(min_length=1, max_length=100)
    description: str = Field("", max_length=500)
    url: str = Field("", max_length=2048)  # start URL, or a pattern containing {page}
    mode: Literal["list", "single"] = "list"
    item: str | None = None
    item_fingerprint: Fingerprint | None = None
    fields: list[RecipeField] = Field(min_length=1, max_length=MAX_FIELDS)
    next: str | None = None
    max_pages: int = Field(1, ge=1, le=MAX_PAGES)
    max_items: int = Field(200, ge=1, le=MAX_ITEMS)
    baseline_items: int | None = Field(None, ge=0, le=100000)
    history: list[HistoryEntry] = Field(default_factory=list, max_length=MAX_HISTORY)

    @field_validator("item", "next")
    @classmethod
    def _sel(cls, v: str | None) -> str | None:
        return check_selector(v) if v else None

    @model_validator(mode="after")
    def _check(self) -> Recipe:
        if self.mode == "list" and not self.item:
            raise ValueError("a list recipe needs an item selector")
        names = [f.name for f in self.fields]
        if len(set(names)) != len(names):
            raise ValueError("field names must be unique")
        return self


# ---- text helpers and patterns ------------------------------------------------------------------
_SKIP_TEXT = {"script", "style", "noscript", "template"}
_INLINE = {"b", "i", "em", "strong", "u", "sup", "sub", "br", "wbr", "mark", "small", "abbr", "span"}


def node_text(n) -> str:
    """Visible text of an element with whitespace collapsed (script and style text excluded)."""
    parts = [
        c.text_content or ""
        for c in n.traverse(include_text=True)
        if c.tag == "-text" and c.parent is not None and c.parent.tag not in _SKIP_TEXT
    ]
    return " ".join("".join(parts).split())


_NUM = re.compile(r"^[+-]?\d[\d,.\s]*%?$")
_CUR = r"[$€£¥₹]|USD|EUR|GBP|CAD|AUD|Rs\.?|kr"
_PRICE = re.compile(rf"^(?:{_CUR})\s?\d[\d,.\s]*$|^\d[\d,.\s]*\s?(?:{_CUR})$|^(?:from|only|now|was)?\s?(?:{_CUR})\s?\d[\d,.]*$", re.IGNORECASE)
_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?"
_DATE = re.compile(
    rf"^(?:\d{{4}}-\d{{2}}-\d{{2}}(?:[T ]\d{{2}}:\d{{2}}.*)?|\d{{1,2}}[/.]\d{{1,2}}[/.]\d{{2,4}}|"
    rf"{_MONTH}\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+\d{{4}}|\d{{1,2}}(?:st|nd|rd|th)?\s+{_MONTH},?\s+\d{{4}})$",
    re.IGNORECASE,
)
_FAMILY = {"number": "numeric", "price": "numeric", "date": "date", "url": "url", "text": "text", "empty": "empty"}


def kind_of(value: str) -> str:
    v = (value or "").strip()
    if not v:
        return "empty"
    if len(v) <= 24 and _PRICE.match(v):
        return "price"
    if len(v) <= 24 and _NUM.match(v):
        return "number"
    if len(v) <= 40 and _DATE.match(v):
        return "date"
    if re.match(r"^(?:https?://|/)\S+$", v):
        return "url"
    return "text:" + ("short" if len(v) <= 20 else "medium" if len(v) <= 80 else "long")


def family(pattern: str) -> str:
    return _FAMILY.get(pattern.split(":")[0], "text")


def dominant(values: list[str]) -> tuple[str, float]:
    """Most common pattern among non-empty values and the share of values in its family."""
    kinds = [kind_of(v) for v in values if v and v.strip()]
    if not kinds:
        return "", 0.0
    fams = Counter(family(k) for k in kinds)
    fam, n = fams.most_common(1)[0]
    pat = Counter(k for k in kinds if family(k) == fam).most_common(1)[0][0]
    return pat, n / len(kinds)


# ---- stable vs volatile names -------------------------------------------------------------------
_HASHY_PREFIX = re.compile(r"^(css|sc|jsx|styled|emotion|svelte|astro|chakra|mui|makestyles|tw|jss|ng)-", re.IGNORECASE)
_UTILITY = {"flex", "grid", "block", "inline", "hidden", "relative", "absolute", "fixed", "container", "row",
            "clearfix", "clear", "sr-only", "visible", "invisible", "active", "selected", "open", "show", "hide"}
_UTIL_RE = re.compile(
    r"^-?(?:m|p)[trblxy]?-?\d|^col(?:-(?:xs|sm|md|lg|xl|xxl))?(?:-\d+)?$|"
    r"^(?:text|bg|border|w|h|min|max|gap|rounded|font|items|justify|shadow|d|float|align|opacity|z|space|"
    r"leading|tracking|overflow|cursor|order|self|content|place|flex|grid|is|has)-"
)
_IDENT = re.compile(r"^-?[A-Za-z_][A-Za-z0-9_-]*$")
_CAMEL = re.compile(r"^[a-z]+(?:[A-Z][a-z]+)+$")
_VOLATILE_ATTR = re.compile(r"^data-(?:v-|reactid|react|emotion|styled|n-|radix|sentry|ssr|rh|gtm|ga|track|hydrat|astro|svelte)", re.IGNORECASE)


def _hashy_token(t: str) -> bool:
    if len(t) >= 5 and re.search(r"\d", t) and re.search(r"[A-Za-z]", t):
        return True
    if re.fullmatch(r"[0-9a-f]{6,}", t):
        return True
    return bool(
        re.fullmatch(r"[A-Za-z]{6,}", t) and re.search(r"[a-z]", t)
        and len(re.findall(r"[A-Z]", t)) >= 2 and not _CAMEL.match(t)
    )


def is_stable_class(c: str) -> bool:
    """False for hashed CSS-module / CSS-in-JS names and utility classes that change with styling."""
    if not c or len(c) > 60 or not _IDENT.match(c) or c.startswith(("_", "-")):
        return False
    if _HASHY_PREFIX.match(c) or c in _UTILITY or _UTIL_RE.match(c):
        return False
    return not any(_hashy_token(t) for t in re.split(r"[-_]", c) if t)


def is_stable_value(v: str) -> bool:
    """For id / data-* values: short, not an opaque number, uuid or hash."""
    if not v or len(v) > 60 or "\n" in v or "\r" in v:
        return False
    if re.fullmatch(r"[\d\s.,:-]+", v) or re.fullmatch(r"[0-9a-fA-F-]{8,}", v):
        return False
    return not any(_hashy_token(t) for t in re.split(r"[-_\s]", v) if t.isalnum() and len(t) >= 5 and re.search(r"\d", t))


def stable_classes(el) -> list[str]:
    return [c for c in (el.attributes.get("class") or "").split() if is_stable_class(c)]


def stable_attrs(el) -> list[tuple[str, str]]:
    """Attributes worth anchoring a selector to, most reliable first."""
    a = el.attributes
    out: list[tuple[str, str]] = []
    for name in ("itemprop", "id"):
        v = a.get(name)
        if v and is_stable_value(v) and (name != "id" or _IDENT.match(v)):
            out.append((name, v))
    out += sorted((k, v) for k, v in a.items() if k.startswith("data-") and v and not _VOLATILE_ATTR.match(k) and is_stable_value(v))
    for name in ("role", "aria-label", "name"):
        v = a.get(name)
        if v and len(v) <= 60 and "\n" not in v:
            out.append((name, v))
    return out[:8]


def _esc(v: str) -> str:
    return v.replace("\\", "\\\\").replace('"', '\\"')


# ---- DOM helpers --------------------------------------------------------------------------------
def nid(n) -> int:
    return n.mem_id


def sel_all(scope, sel: str) -> list:
    """Elements below `scope` matching `sel` (selectolax also returns the scope itself; drop it)."""
    try:
        found = scope.css(sel)
    except Exception:  # noqa: BLE001
        return []
    me = nid(scope)
    return [n for n in found if nid(n) != me]


def sel_first(scope, sel: str):
    found = sel_all(scope, sel)
    return found[0] if found else None


def descendants(scope, cap: int = 400) -> list:
    try:
        found = scope.css("*")
    except Exception:  # noqa: BLE001
        return []
    me = nid(scope)
    return [n for n in found if nid(n) != me and n.tag not in _SKIP_TEXT | {"svg", "path", "br", "hr", "head"}][:cap]


def _has_element_children(el) -> bool:
    return any(True for _ in el.iter())


def is_leaf(el) -> bool:
    kids = list(el.iter())
    return all(k.tag in _INLINE and not any(True for _ in k.iter()) for k in kids)


def _label(el) -> str:
    return ".".join([el.tag, *stable_classes(el)[:2]])


def _siblings(el) -> list:
    p = el.parent
    return list(p.iter()) if p is not None else [el]


def make_fingerprint(el, scope, text: str = "", levels: int = 4) -> Fingerprint:
    anc, cur = [], el.parent
    while cur is not None and len(anc) < levels and cur.tag not in ("body", "html", "-document"):
        anc.append(_label(cur))
        if scope is not None and nid(cur) == nid(scope):
            break
        cur = cur.parent
    sibs = _siblings(el)
    pos = next((i for i, s in enumerate(sibs) if nid(s) == nid(el)), 0)
    return Fingerprint(
        tag=el.tag,
        classes=stable_classes(el)[:8],
        attrs={k: v[:80] for k, v in stable_attrs(el)},
        ancestors=anc,
        position=pos,
        siblings=len(sibs),
        pattern=kind_of(text) if text else "",
        text=text[:200],
    )


def shape_of(el) -> dict[str, int]:
    c = Counter(n.tag for n in descendants(el, 300))
    return dict(c.most_common(20))


def shape_sim(a: dict[str, int], b: dict[str, int]) -> float:
    keys = set(a) | set(b)
    if not keys:
        return 1.0
    lo = sum(min(a.get(k, 0), b.get(k, 0)) for k in keys)
    hi = sum(max(a.get(k, 0), b.get(k, 0)) for k in keys)
    return lo / hi if hi else 1.0


# ---- extraction ---------------------------------------------------------------------------------
def extract_value(el, how: str, base_url: str) -> str | None:
    if how == "text":
        v = node_text(el)
    elif how in ("href", "src"):
        raw = (el.attributes.get(how) or (el.attributes.get("data-src") if how == "src" else "") or "").strip()
        if not raw:
            return None
        url = urljoin(base_url, raw) if base_url else raw
        if urlsplit(url).scheme not in ("http", "https", ""):
            return None
        v = url
    else:
        v = " ".join((el.attributes.get(how[5:]) or "").split())
    return v[:MAX_VALUE] if v else None


def field_value(scope, f: RecipeField, base_url: str):
    """The value of one field inside `scope`: a string, a list (multiple) or None."""
    found = sel_all(scope, f.selector)
    if f.multiple:
        vals, seen = [], set()
        for n in found:
            v = extract_value(n, f.extract, base_url)
            if v and v not in seen:
                seen.add(v)
                vals.append(v)
            if len(vals) >= MAX_MULTI:
                break
        return vals
    for n in found:
        v = extract_value(n, f.extract, base_url)
        if v:
            return v
    return None


def _flat(v) -> list[str]:
    return v if isinstance(v, list) else ([v] if v else [])


def apply_page(tree: HTMLParser, base_url: str, recipe: Recipe, limit: int) -> tuple[list[dict], dict, int]:
    """Rows for one parsed page, plus per-field raw stats: {name: {matched, filled, values}} and the
    number of items found (before the max_items cut)."""
    root = tree.body or tree.root
    stats = {f.name: {"matched": 0, "filled": 0, "values": []} for f in recipe.fields}
    scopes = [tree.root] if recipe.mode == "single" else sel_all(root, recipe.item)
    found = len(scopes)
    rows = []
    for scope in scopes[:limit]:
        row = {}
        for f in recipe.fields:
            st = stats[f.name]
            st["matched"] += len(sel_all(scope, f.selector))
            val = field_value(scope, f, base_url)
            row[f.name] = val
            flat = _flat(val)
            if flat:
                st["filled"] += 1
            st["values"].extend(flat[:3])
        rows.append(row)
    return rows, stats, found


# ---- health -------------------------------------------------------------------------------------
def assess(recipe: Recipe, stats: dict, items: int, rows_n: int) -> dict:
    """Health report. Unhealthy when the item selector matches nothing, a field that was reliably
    filled (required, or at least half filled in the last good run) collapses to under half of that
    fill rate, or a field's values changed kind (numeric -> text, date -> text, ...)."""
    reasons: list[str] = []
    fields = []
    if recipe.mode == "list" and items == 0:
        reasons.append("The item selector matches 0 elements.")
    n = max(rows_n, 1)
    for f in recipe.fields:
        st = stats[f.name]
        fill = st["filled"] / n if rows_n else 0.0
        pat, share = dominant(st["values"])
        expected = f.fingerprint.pattern if f.fingerprint else ""
        pattern_ok = True
        if expected and pat:
            if family(pat) != family(expected):
                pattern_ok = False
            elif family(expected) != "text" and share < 0.6:
                pattern_ok = False  # a numeric/date/url field where fewer than 60% of values still look like it
        baseline = f.baseline_fill
        floor = COLLAPSE_RATIO * (baseline if baseline is not None else 0.8)
        status = "ok"
        reliable = f.required or (baseline or 0) >= 0.5  # a field that used to be filled is expected to stay filled
        if recipe.mode == "list" and items == 0:
            status = "missing"
        elif st["matched"] == 0:
            status = "missing" if reliable else "empty"
        elif fill < floor or (fill == 0 and (baseline or 0) > 0):
            status = "collapsed" if reliable else "empty"
        if status == "ok" and not pattern_ok:
            status = "pattern_changed"
        if status in ("missing", "collapsed") and items:
            reasons.append(f"Field '{f.name}' is {'not found' if status == 'missing' else 'mostly empty'}"
                           f" ({fill:.0%} filled" + (f", was {baseline:.0%}" if baseline is not None else "") + ").")
        elif status == "pattern_changed":
            reasons.append(f"Values of '{f.name}' no longer look like {expected.split(':')[0]} (now {pat.split(':')[0]}).")
        fields.append({
            "name": f.name, "selector": f.selector, "matched": st["matched"], "filled": st["filled"],
            "fill_rate": round(fill, 3), "baseline_fill": baseline, "pattern": pat, "expected_pattern": expected,
            "pattern_ok": pattern_ok, "status": status, "required": f.required, "examples": st["values"][:3],
        })
    healthy = not reasons
    return {"healthy": healthy, "reasons": reasons, "items": items, "fields": fields}


def baseline_of(recipe: Recipe, health: dict) -> dict:
    """What to remember from a healthy run: fill rates and a few example values (never the rows)."""
    return {
        "items": health["items"],
        "fields": {
            f["name"]: {"fill_rate": f["fill_rate"], "examples": f["examples"], "pattern": f["pattern"]}
            for f in health["fields"]
        },
    }


# ---- fetching and running -----------------------------------------------------------------------
_CACHE: OrderedDict[str, tuple[float, str, str]] = OrderedDict()


def cache_put(url: str, final_url: str, html: str) -> None:
    """A few seconds of memory so the live preview does not re-fetch on every edit. Only holds pages
    that already came through the guarded fetcher; nothing is written to disk."""
    _CACHE[url] = (time.monotonic(), html, final_url)
    _CACHE.move_to_end(url)
    while len(_CACHE) > PREVIEW_ENTRIES:
        _CACHE.popitem(last=False)


def cache_get(url: str) -> tuple[str, str] | None:
    hit = _CACHE.get(url)
    if hit and time.monotonic() - hit[0] < PREVIEW_TTL:
        return hit[1], hit[2]
    _CACHE.pop(url, None)
    return None


async def get_html(fetcher: Fetcher, url: str, *, use_cache: bool = False) -> tuple[str, str, bool]:
    """(html, final_url, truncated). Raises BlockedTarget, RobotsDisallowed or FetchError."""
    if use_cache and (hit := cache_get(url)):
        return hit[0], hit[1], False
    res = await fetcher.fetch(url, max_bytes=MAX_BYTES)
    if res.status >= 400:
        raise FetchError(f"the page returned HTTP {res.status}")
    if res.content_type and "html" not in res.content_type.lower() and "xml" not in res.content_type.lower():
        raise FetchError("that URL is not an HTML page")
    cache_put(url, res.final_url, res.text)
    return res.text, res.final_url, res.truncated


def _page_url(pattern: str, n: int) -> str:
    return pattern.replace("{page}", str(n))


async def run_recipe(fetcher: Fetcher, recipe: Recipe, url: str | None = None, max_pages: int | None = None,
                     preview: bool = False) -> dict:
    start = (url or recipe.url or "").strip()
    if not start:
        raise ValueError("this recipe has no start URL")
    pages_limit = 1 if preview else min(max_pages or recipe.max_pages, MAX_PAGES)
    numbered = "{page}" in start
    host = urlsplit(_page_url(start, 1)).hostname
    rows: list[dict] = []
    pages: list[dict] = []
    warnings: list[str] = []
    all_stats: dict | None = None
    total_items = 0
    truncated = False
    visited: set[str] = set()
    current = _page_url(start, 1)
    for n in range(1, pages_limit + 1):
        if current in visited:
            break
        visited.add(current)
        html, final, trunc = await get_html(fetcher, current, use_cache=preview and n == 1)
        truncated = truncated or trunc
        tree = HTMLParser(html)
        page_rows, stats, found = apply_page(tree, final, recipe, max(0, recipe.max_items - len(rows)))
        if found == 0 and not rows and n == 1:
            page = extract(html, final)
            if challenge := is_challenge(html, page):
                warnings.append(f"{CHALLENGE_WARNING} ({challenge})")
            elif needs_browser(html, page):
                warnings.append("This page looks like it is built with JavaScript. Recipes read the static HTML only.")
        pages.append({"url": final, "items": found, "rows": len(page_rows)})
        total_items += found
        rows.extend(page_rows)
        if all_stats is None:
            all_stats = stats
        else:
            for k, v in stats.items():
                all_stats[k]["matched"] += v["matched"]
                all_stats[k]["filled"] += v["filled"]
                all_stats[k]["values"].extend(v["values"])
        if len(rows) >= recipe.max_items:
            truncated = truncated or found > len(page_rows)
            if found > len(page_rows) or n < pages_limit:
                warnings.append(f"Stopped at the limit of {recipe.max_items} items.")
            break
        if recipe.mode == "single" or found == 0 or n >= pages_limit:
            break
        if numbered:
            current = _page_url(start, n + 1)
        else:
            nxt = None
            if recipe.next:
                a = sel_first(tree.body or tree.root, recipe.next)
                href = (a.attributes.get("href") or "").strip() if a is not None else ""
                if href:
                    nxt = urljoin(final, href).split("#", 1)[0]
            if not nxt or urlsplit(nxt).hostname != host:
                break
            current = nxt
    stats = all_stats or {f.name: {"matched": 0, "filled": 0, "values": []} for f in recipe.fields}
    health = assess(recipe, stats, total_items, len(rows))
    if truncated:
        warnings.append("A page was cut at the size limit, so some items may be missing.")
    out = {"url": start, "pages": pages, "rows": rows, "item_count": total_items, "health": health,
           "warnings": warnings, "truncated": truncated}
    if health["healthy"]:
        out["baseline"] = baseline_of(recipe, health)
    return out


# ---- finding repeated structure -----------------------------------------------------------------
_NOT_ITEMS = {"option", "a", "br", "td", "th", "script", "style", "tbody", "thead", "html", "body", "head", "span", "b",
              "i", "em", "strong", "label", "button", "input", "dt", "dd", "source", "path", "g"}


class Group:
    def __init__(self, members: list, key: tuple):
        self.members, self.key = members, key
        self.score = 0.0
        self.stable = bool(key[1])

    @property
    def n(self) -> int:
        return len(self.members)


def find_groups(root, min_n: int = 3) -> list[Group]:
    """Sets of elements that repeat with the same tag, first stable class and parent kind."""
    buckets: dict[tuple, list] = {}
    for el in root.css("*")[:MAX_ELEMENTS]:
        if el.tag in _NOT_ITEMS or el.parent is None:
            continue
        cls = stable_classes(el)
        p = el.parent
        pc = stable_classes(p) if p.tag not in ("body", "html") else []
        buckets.setdefault((el.tag, cls[0] if cls else "", p.tag, pc[0] if pc else ""), []).append(el)
    groups = []
    for key, members in buckets.items():
        if len(members) < min_n:
            continue
        ids = {nid(m) for m in members[:200]}
        if any(m.parent is not None and nid(m.parent) in ids for m in members[:10]):
            continue  # nested copies of itself (recursive menus and the like)
        if sum(1 for m in members[:10] if _in_chrome(m)) > len(members[:10]) // 2:
            continue
        groups.append(Group(members, key))
    return groups


def score_group(g: Group) -> float:
    sample = g.members[:30]
    texts = [node_text(m) for m in sample]
    avg = sum(len(t) for t in texts) / len(sample)
    if avg < 12:
        return 0.0
    link = sum(1 for m in sample if m.css_first("a[href]")) / len(sample)
    img = sum(1 for m in sample if m.css_first("img")) / len(sample)
    leaves = sum(1 for m in sample for d in descendants(m, 60) if not _has_element_children(d) and node_text(d)) / len(sample)
    richness = 1 + link + 0.7 * img + (0.5 if leaves >= 3 else 0)
    penalty = 0.4 if g.key[0] in ("p", "div") and not g.key[1] and link < 0.5 else 1.0
    bonus = 1.15 if g.stable else 1.0
    return min(g.n, 50) ** 0.8 * min(avg, 200) ** 0.5 * richness * penalty * bonus


def _lca(members: list):
    ids = {nid(m) for m in members}
    cur = members[0].parent
    while cur is not None:
        inside = {nid(n) for n in cur.css("*")}
        if ids <= inside:
            return cur
        cur = cur.parent
    return None


def _anchor_selectors(el, scope, depth: int = 3) -> list[str]:
    """Short selectors for ancestors of el below scope that carry a stable attribute or class."""
    out, cur = [], el.parent
    for _ in range(depth):
        if cur is None or cur.tag in ("body", "html") or nid(cur) == nid(scope):
            break
        attrs = stable_attrs(cur)
        cls = stable_classes(cur)
        if attrs:
            out.append(f'{cur.tag}[{attrs[0][0]}="{_esc(attrs[0][1])}"]')
        if cls:
            out.append(f"{cur.tag}.{cls[0]}")
        cur = cur.parent
    return out


def candidate_selectors(el, scope) -> list[str]:
    """Selectors that could pick `el` inside `scope`, most stable first: itemprop/id/data-/role/aria
    attributes, then stable classes, then anchored on a stable ancestor, then structural."""
    tag = el.tag
    out: list[str] = []
    for name, val in stable_attrs(el):
        out.append(f'{tag}[{name}="{_esc(val)}"]')
        if name.startswith("data-"):
            out.append(f"{tag}[{name}]")
    cls = stable_classes(el)
    out += [f"{tag}.{c}" for c in cls]
    if len(cls) >= 2:
        out.append(f"{tag}.{cls[0]}.{cls[1]}")
    out += [f".{c}" for c in cls]
    tails = [f"{tag}.{c}" for c in cls[:2]] + [tag]
    for anc in _anchor_selectors(el, scope):
        for t in tails:
            out += [f"{anc} > {t}", f"{anc} {t}"]
    # structural: position among same-tag siblings, then the whole path below the scope
    chain, cur = [], el
    while cur is not None and nid(cur) != nid(scope) and cur.tag not in ("body", "html") and len(chain) < 8:
        same = [s for s in _siblings(cur) if s.tag == cur.tag]
        idx = next((i for i, s in enumerate(same) if nid(s) == nid(cur)), 0) + 1
        seg = cur.tag + (f":nth-of-type({idx})" if len(same) > 1 else "")
        chain.append(seg)
        cur = cur.parent
        if len(chain) == 2:
            out.append(" > ".join(reversed(chain)))
    out.append(" > ".join(reversed(chain)))
    seen: set[str] = set()
    return [s for s in out if not (s in seen or seen.add(s)) and len(s) <= MAX_SELECTOR]


def choose_selector(targets: list[tuple], multiple: bool = False) -> tuple[str, float]:
    """The most stable selector that picks the target element in each (scope, element) pair.
    Returns (selector, agreement) where agreement is the share of pairs it picks correctly."""
    first_scope, first_el = targets[0]
    cands = candidate_selectors(first_el, first_scope)
    for scope, el in targets[1:3]:  # a few alternatives from other items help when the first is odd
        cands += [c for c in candidate_selectors(el, scope) if c not in cands]
    scored: list[tuple[str, float, float]] = []
    for c in cands:
        ok = uniq = 0
        for scope, el in targets:
            ms = sel_all(scope, c)
            hit = bool(ms) and (any(nid(m) == nid(el) for m in ms) if multiple else nid(ms[0]) == nid(el))
            ok += hit
            uniq += hit and len(ms) == 1
        scored.append((c, ok / len(targets), uniq / len(targets)))
    best = max((s[1] for s in scored), default=0.0)
    if best == 0:
        return cands[-1] if cands else first_el.tag, 0.0
    thr = best * 0.9
    for c, ag, uq in scored:
        if ag >= thr and (multiple or uq >= ag * 0.9):
            return c, ag
    for c, ag, _ in scored:
        if ag >= thr:
            return c, ag
    return scored[0][0], scored[0][1]


def choose_item_selector(members: list, root) -> tuple[str, float]:
    """A selector that picks exactly `members` in the document (scored by F1 against the set)."""
    ids = {nid(m) for m in members}
    tag = members[0].tag
    common = set(stable_classes(members[0]))
    for m in members[1:]:
        common &= set(stable_classes(m))
    cls = [c for c in stable_classes(members[0]) if c in common]
    tails = ([f"{tag}.{cls[0]}.{cls[1]}"] if len(cls) >= 2 else []) + [f"{tag}.{c}" for c in cls] + [tag]
    cands = list(tails)
    lca = _lca(members)
    if lca is not None and lca.tag not in ("body", "html"):
        sel, _ = choose_selector([(root, lca)])
        for t in tails:
            cands += [f"{sel} > {t}", f"{sel} {t}"]
    p = members[0].parent
    if p is not None and p.tag not in ("body", "html"):
        for a in candidate_selectors(p, root)[:6]:
            for t in tails:
                cands.append(f"{a} > {t}")
    best, best_f1 = cands[0], -1.0
    for c in dict.fromkeys(cands):
        got = {nid(n) for n in sel_all(root, c)}
        hit = len(got & ids)
        f1 = 2 * hit / (len(got) + len(ids)) if got else 0.0
        if f1 > best_f1 + 1e-9:
            best, best_f1 = c, f1
        if f1 >= 0.999:
            break
    return best, max(best_f1, 0.0)


# ---- suggesting a recipe ------------------------------------------------------------------------
def _slug(s: str, default: str = "text") -> str:
    s = re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")[:30]
    return s or default


def _name_for(el, kind: str, taken: set[str]) -> str:
    base = kind if kind not in ("text", "number") else ""
    if not base:
        for name, val in stable_attrs(el):
            if name == "itemprop":
                base = _slug(val)
                break
    if not base:
        cls = stable_classes(el)
        base = _slug(cls[0]) if cls else ""
    if not base:
        base = "text"
    name, i = base, 2
    while name in taken:
        name, i = f"{base}_{i}", i + 1
    taken.add(name)
    return name


def _fill_examples(f: RecipeField, scopes: list, base_url: str) -> RecipeField:
    vals = [field_value(s, f, base_url) for s in scopes]
    flat = [_flat(v) for v in vals]
    f.baseline_fill = round(sum(1 for x in flat if x) / max(len(scopes), 1), 3)
    seen: list[str] = []
    for x in flat:
        for v in x[:2]:
            if v not in seen:
                seen.append(v)
    f.examples = [v[:200] for v in seen[:5]]
    return f


def _finish_field(f: RecipeField, el, scopes: list, base_url: str) -> RecipeField | None:
    f.multiple = len(sel_all(scopes[0], f.selector)) > 1 and f.extract == "text" and not f.required
    _fill_examples(f, scopes, base_url)
    if not f.baseline_fill or f.baseline_fill < 0.3:
        return None
    sample = _flat(field_value(scopes[0], f, base_url))
    text = sample[0] if sample else extract_value(el, f.extract, base_url) or ""
    f.fingerprint = make_fingerprint(el, scopes[0], text)
    return f


def propose_item_fields(items: list, base_url: str) -> list[RecipeField]:
    scopes = items[:30]
    ex = max(items[:5], key=lambda n: len(node_text(n)))
    scopes = [ex] + [s for s in scopes if nid(s) != nid(ex)]
    taken: set[str] = set()
    fields: list[RecipeField] = []
    used: set[tuple[str, str]] = set()

    covered: set[tuple[int, str]] = set()  # elements already taken by a field (including the rest of a repeated group)

    def add(name_kind: str, el, how: str, required=False) -> None:
        if len(fields) >= 14 or (nid(el), how) in covered:
            return
        # a class shared by several same-kind elements in the item (tags, authors...) is one "many" field
        sel, _ = choose_selector([(ex, el)], multiple=True)
        group = sel_all(ex, sel)
        if len(group) > 1 and all(g.tag == el.tag and is_leaf(g) for g in group) and how == "text":
            covered.update((nid(g), how) for g in group)
        else:
            sel, _ = choose_selector([(ex, el)])
            covered.add((nid(el), how))
        name = _name_for(el, name_kind, taken)
        if (sel, how) in used:
            taken.discard(name)
            return
        f = _finish_field(RecipeField(name=name, selector=sel, extract=how, required=required), el, scopes, base_url)
        if f is None:
            taken.discard(name)
            return
        used.add((sel, how))
        if f.multiple and not f.name.endswith("s") and f.name + "s" not in taken:
            taken.discard(f.name)
            f.name = f.name + "s"
            taken.add(f.name)
        fields.append(f)

    desc = descendants(ex)
    leaves = [d for d in desc if is_leaf(d) and (node_text(d) or d.tag == "img")]
    heading = next((d for d in leaves if d.tag in ("h1", "h2", "h3", "h4", "h5", "h6")
                    or (d.parent is not None and d.parent.tag in ("h1", "h2", "h3", "h4", "h5", "h6"))), None)
    anchors = [d for d in desc if d.tag == "a" and d.attributes.get("href") and node_text(d)]
    if heading is not None:
        title = heading
    else:  # no heading: the longest piece of text in the item is the best guess for what it is called
        text_leaves = [d for d in leaves if d.tag != "img" and node_text(d)]
        title = max(text_leaves, key=lambda d: len(node_text(d)), default=None)
    if title is not None and len(node_text(title)) < 3:
        title = None
    link_el = None
    if title is not None:
        how = "text"
        if title.tag == "a":
            link_el = title
            alt = (title.attributes.get("title") or "").strip()
            shown = node_text(title)
            if alt and shown.endswith(("...", "…")) and alt.startswith(shown.rstrip(".… ")) and len(alt) > len(shown) - 3:
                how = "attr:title"  # the visible text is cut short; the title attribute has the full name
        add("title", title, how, required=True)
        covered.add((nid(title), "text"))  # the same words again as a second field would only be noise
    if link_el is None:
        link_el = next(iter(anchors), None)
    if link_el is not None:
        add("link", link_el, "href")
    img = next((d for d in desc if d.tag == "img" and (d.attributes.get("src") or d.attributes.get("data-src"))), None)
    if img is not None:
        add("image", img, "src")
    tdate = next((d for d in desc if d.tag == "time" and d.attributes.get("datetime")), None)
    if tdate is not None:
        add("date", tdate, "attr:datetime")
    for el in leaves:
        if el.tag in ("img", "time", "button", "input", "select", "label") or (nid(el), "href") in covered:
            continue
        text = node_text(el)
        if not text or len(text) > 300:
            continue
        kind = kind_of(text)
        add(kind.split(":")[0] if kind in ("price", "date") else "text", el, "text")
    return fields


def propose_single_fields(root, base_url: str) -> list[RecipeField]:
    scopes = [root]
    fields: list[RecipeField] = []
    taken: set[str] = set()

    def add(name: str, el, how: str, required=False) -> None:
        sel, _ = choose_selector([(root, el)])
        f = _finish_field(RecipeField(name=_unique(name, taken), selector=sel, extract=how, required=required),
                          el, scopes, base_url)
        if f is not None and len(fields) < 12:
            fields.append(f)

    h1 = root.css_first("h1")
    if h1 is not None and node_text(h1):
        add("title", h1, "text", required=True)
    meta = root.css_first('meta[name="description"]') or root.css_first('meta[property="og:description"]')
    if meta is not None and meta.attributes.get("content"):
        add("description", meta, "attr:content")
    og = root.css_first('meta[property="og:image"]')
    if og is not None and og.attributes.get("content"):
        add("image", og, "attr:content")
    t = root.css_first("time[datetime]")
    if t is not None:
        add("date", t, "attr:datetime")
    for el in root.css("[itemprop]")[:8]:
        if is_leaf(el) and node_text(el) and el.tag != "meta":
            add(el.attributes.get("itemprop") or "prop", el, "text")
    for el in descendants(root, 3000):
        if is_leaf(el) and kind_of(node_text(el)) == "price" and (stable_classes(el) or stable_attrs(el)):
            add("price", el, "text")
            break
    h2 = [h for h in root.css("h2") if node_text(h)]
    if h2:
        sel, _ = choose_selector([(root, h2[0])], multiple=True)
        f = _finish_field(RecipeField(name=_unique("headings", taken), selector=sel, extract="text"), h2[0], scopes, base_url)
        if f is not None:
            f.multiple = len(h2) > 1
            fields.append(f)
    return fields


def _unique(name: str, taken: set[str]) -> str:
    base, i, out = name, 2, name
    while out in taken:
        out, i = f"{base}_{i}", i + 1
    taken.add(out)
    return out


def _group_summary(g: Group, root, base_url: str) -> dict:
    sel, quality = choose_item_selector(g.members, root)
    return {"selector": sel, "count": g.n, "match": round(quality, 2), "score": round(g.score, 1),
            "sample": node_text(g.members[0])[:120]}


def suggest_recipe(html: str, url: str, item: str | None = None) -> dict:
    """Propose a recipe for a page. `item` pins the item container (one of the candidates)."""
    tree = HTMLParser(html)
    root = tree.body or tree.root
    base = url
    groups = find_groups(root)
    for g in groups:
        g.score = score_group(g)
    groups = sorted((g for g in groups if g.score > 0), key=lambda g: -g.score)[:6]
    candidates = [_group_summary(g, root, base) for g in groups[:4]]
    host = urlsplit(url).hostname or "page"
    title_node = tree.css_first("title")
    page_title = node_text(title_node) if title_node is not None else ""
    recipe_item = None
    members: list = []
    if item:
        check_selector(item)
        members = sel_all(root, item)
        recipe_item = item if len(members) >= 2 else None
    if recipe_item is None and groups:
        top = groups[0]
        members = top.members
        recipe_item = candidates[0]["selector"]
    if recipe_item is not None and len(members) >= 2:
        fields = propose_item_fields(members[:MAX_ITEMS], base)
        mode = "list"
    else:
        fields, mode, recipe_item = propose_single_fields(tree.root, base), "single", None
    if not fields:
        raise ValueError("no repeated items or readable fields were found on this page (it may be built with JavaScript)")
    next_sel = None
    for cand in ('a[rel~="next"]', "li.next > a", "a.next", "a.next.page-numbers", ".pagination a.next", "a[aria-label='Next']"):
        n = sel_first(root, cand)
        if n is not None and n.attributes.get("href"):
            next_sel = cand
            break
    item_fp = None
    if mode == "list" and members:
        item_fp = make_fingerprint(members[0], None, node_text(members[0])[:100], levels=3)
        item_fp.shape = shape_of(members[0])
    recipe = Recipe(
        name=(page_title or host)[:100], description=f"Extracts {'repeated items' if mode == 'list' else 'one record'} from {host}.",
        url=url, mode=mode, item=recipe_item, item_fingerprint=item_fp, fields=fields, next=next_sel,
        max_pages=1, max_items=200, baseline_items=len(members) if mode == "list" else None,
    )
    return {"recipe": recipe.model_dump(), "candidates": candidates, "mode": mode}


# ---- healing ------------------------------------------------------------------------------------
def _similar(a: str, b: str) -> float:
    a, b = a.lower().strip(), b.lower().strip()
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if min(len(a), len(b)) >= 4 and (a in b or b in a):
        return 0.85 * min(len(a), len(b)) / max(len(a), len(b)) + 0.1
    a, b = a[:200], b[:200]
    m = SequenceMatcher(None, a, b, autojunk=False)
    if m.real_quick_ratio() < 0.5 or m.quick_ratio() < 0.5:
        return 0.0
    return m.ratio()


def _class_match(a: str, b: str) -> bool:
    if a == b:
        return True
    if min(len(a), len(b)) >= 4 and (a in b or b in a):
        return True
    return SequenceMatcher(None, a, b).ratio() >= 0.8


def _class_sim(a: list[str], b: list[str]) -> float:
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    hit = sum(1 for x in a if any(_class_match(x, y) for y in b))
    return hit / (len(a) + len(b) - hit)


def _label_eq(a: str, b: str) -> bool:
    ta, *ca = a.split(".")
    tb, *cb = b.split(".")
    return ta == tb and (a == b or _class_sim(ca, cb) >= 0.5 or not ca or not cb)


def _chain_sim(a: list[str], b: list[str]) -> float:
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    prev = [0] * (len(b) + 1)
    for x in a:
        cur = [0]
        for j, y in enumerate(b):
            cur.append(prev[j] + 1 if _label_eq(x, y) else max(prev[j + 1], cur[j]))
        prev = cur
    return prev[-1] / max(len(a), len(b))


def _attr_sim(fp: Fingerprint, el) -> float:
    mine = dict(stable_attrs(el))
    if not fp.attrs:
        return -1.0
    s = 0.0
    for k, v in fp.attrs.items():
        if k in mine:
            s += 1.0 if mine[k] == v else 0.5
    return s / len(fp.attrs)


def score_candidate(el, f: RecipeField, base_url: str, val: str) -> float:
    fp = f.fingerprint
    refs = list(f.examples) + ([fp.text] if fp and fp.text else [])
    parts: list[tuple[float, float]] = []  # (weight, score)
    exact = False
    if refs:
        sim = max(_similar(val, r) for r in refs)
        exact = any(val.strip().lower() == r.strip().lower() for r in refs) and len(val) >= 5
        parts.append((0.30, sim))
    if fp:
        if fp.pattern:
            kind = kind_of(val)
            fam_new, fam_old = family(kind), family(fp.pattern)
            parts.append((0.16, 1.0 if kind == fp.pattern else 0.8 if fam_new == fam_old else 0.0))
        if fp.tag:
            parts.append((0.12, 1.0 if el.tag == fp.tag else 0.0))
        if fp.classes:
            parts.append((0.12, _class_sim(stable_classes(el), fp.classes)))
        a = _attr_sim(fp, el)
        if a >= 0:
            parts.append((0.14, a))
        if fp.ancestors:
            parts.append((0.10, _chain_sim([_label(x) for x in _ancestors(el, len(fp.ancestors))], fp.ancestors)))
        if fp.siblings:
            sibs = _siblings(el)
            pos = next((i for i, s in enumerate(sibs) if nid(s) == nid(el)), 0)
            parts.append((0.06, 1.0 / (1 + abs(pos - fp.position)) * (1.0 if len(sibs) == fp.siblings else 0.8)))
    total = sum(w for w, _ in parts)
    if not total:
        return 0.0
    score = sum(w * s for w, s in parts) / total
    if exact:
        score = max(score, 0.78)
    if fp and fp.pattern and family(fp.pattern) not in ("text", "empty") and family(kind_of(val)) != family(fp.pattern):
        score = min(score, GIVE_UP - 0.05)  # a number-like field cannot become a text element
    return score


def _ancestors(el, n: int) -> list:
    out, cur = [], el.parent
    while cur is not None and len(out) < n and cur.tag not in ("body", "html", "-document"):
        out.append(cur)
        cur = cur.parent
    return out


def candidates_in(scope, f: RecipeField, base_url: str, claimed: set) -> list[tuple[float, object, str]]:
    fp = f.fingerprint
    limit = max(300, 3 * len(fp.text) + 60) if fp and fp.text else 400
    out = []
    for el in descendants(scope):
        if f.extract == "text" and (nid(el), "text") in claimed:
            continue
        val = extract_value(el, f.extract, base_url)
        if not val or (f.extract == "text" and len(val) > limit):
            continue
        s = score_candidate(el, f, base_url, val)
        if s > 0:
            out.append((s, el, val))
    out.sort(key=lambda t: -t[0])  # stable: ties keep document order, so the outer element wins...
    # ...except an inner element carrying the same value is the better target (the wrapper adds nothing)
    best = out[0][0] if out else 0
    ties = [t for t in out if t[0] >= best - 0.02 and t[2] == out[0][2]]
    if len(ties) > 1:
        pick = max(ties, key=lambda t: (_depth_below(t[1], scope), t[0]))
        out = [pick] + [t for t in out if t is not pick]
    return out


def _depth_below(el, scope) -> int:
    d, cur = 0, el
    while cur is not None and nid(cur) != nid(scope) and d < 30:
        cur, d = cur.parent, d + 1
    return d


def _item_identity(g: Group, fp: Fingerprint | None) -> float:
    if not fp:
        return 0.5
    m = g.members[0]
    tag = 1.0 if m.tag == fp.tag else 0.0
    cls = _class_sim(stable_classes(m), fp.classes) if fp.classes else 0.5
    return 0.6 * tag + 0.4 * cls


def find_new_items(root, recipe: Recipe, base_url: str) -> tuple[Group | None, float, list[Group]]:
    """The repeated container in the new DOM that best matches the old items."""
    groups = find_groups(root, min_n=2)
    if not groups:
        return None, 0.0, []
    fp = recipe.item_fingerprint
    shape_old = fp.shape if fp else {}
    pre = []
    for g in groups:
        g.score = score_group(g)
        if g.score <= 0:
            continue
        sh = shape_sim(shape_old, shape_of(g.members[0])) if shape_old else 0.5
        pre.append((sh * 0.6 + _item_identity(g, fp) * 0.4, g))
    pre.sort(key=lambda t: -t[0])
    best: tuple[float, Group] | None = None
    scored: list[Group] = []
    fields = [f for f in recipe.fields if f.fingerprint or f.examples][:6]
    for pre_score, g in pre[:6]:
        sample = g.members[:3]
        fscores = []
        for f in fields:
            for s in sample:
                c = candidates_in(s, f, base_url, set())
                fscores.append(c[0][0] if c else 0.0)
        field_score = sum(fscores) / len(fscores) if fscores else 0.5
        count_sim = (min(g.n, recipe.baseline_items) / max(g.n, recipe.baseline_items)) if recipe.baseline_items else 0.5
        shape = shape_sim(shape_old, shape_of(g.members[0])) if shape_old else 0.5
        total = 0.40 * field_score + 0.25 * shape + 0.15 * count_sim + 0.20 * _item_identity(g, fp)
        g.final = total  # type: ignore[attr-defined]
        scored.append(g)
        # equal scores: prefer the deeper (inner) element, which is the item rather than a wrapper
        if best is None or total > best[0] + 0.01 or (abs(total - best[0]) <= 0.01 and
                                                       _depth_below(g.members[0], root) > _depth_below(best[1].members[0], root)):
            best = (total, g)
    if best is None:
        return None, 0.0, scored
    return best[1], best[0], scored


def _heal_field(f: RecipeField, items: list, base_url: str, claimed: set) -> dict:
    """Best replacement selector for one field, searched in the sample items of the new DOM."""
    sample = items[:8]
    picks = []
    for idx, scope in enumerate(sample):
        c = candidates_in(scope, f, base_url, claimed)
        if c:
            picks.append((idx, scope, c))
    if not picks:
        return {"found": False, "confidence": 0.0, "note": "no element resembles this field"}
    top = [(p[2][0][0]) for p in picks]
    mean = sum(top) / len(sample)  # items with no candidate count as 0
    if max(top) < GIVE_UP or mean < GIVE_UP * 0.8:
        return {"found": False, "confidence": round(mean, 2), "note": "nothing on the page resembles this field closely enough"}
    targets = [(scope, c[0][1]) for _, scope, c in picks if c[0][0] >= GIVE_UP]
    sel, agree = choose_selector(targets, multiple=f.multiple)
    # re-measure the chosen selector on every item, not only the sample
    new_f = f.model_copy(update={"selector": sel})
    vals = [field_value(s, new_f, base_url) for s in items]
    flat = [_flat(v) for v in vals]
    fill = sum(1 for x in flat if x) / max(len(items), 1)
    conf = mean * (0.5 + 0.5 * agree)
    runner = [p[2][1][0] for p in picks if len(p[2]) > 1 and p[2][1][2] != p[2][0][2]]
    if runner and max(runner) >= top[0] - 0.03 and top[0] < 0.9:
        conf *= 0.9  # a second element is almost as good a match: ambiguous
    all_vals = [v for x in flat for v in x]
    pat, _ = dominant(all_vals)
    notes = []
    if f.fingerprint and f.fingerprint.pattern and pat and family(pat) != family(f.fingerprint.pattern):
        conf *= 0.5
        notes.append("values look different from before")
    if fill < 0.5:
        conf *= 0.7
        notes.append(f"only {fill:.0%} of items have a value")
    for _, scope, c in picks:
        claimed.add((nid(c[0][1]), "text"))
    return {"found": True, "selector": sel, "confidence": round(min(conf, 0.99), 2), "fill": round(fill, 3),
            "pattern": pat, "examples": [v[:200] for v in all_vals[:5]], "note": "; ".join(notes),
            "element": picks[0][2][0][1], "scope": picks[0][1], "text": all_vals[0] if all_vals else ""}


def heal_recipe(html: str, url: str, recipe: Recipe) -> dict:
    """Compare the recipe against the page as it is now and propose repairs. Never modifies `recipe`."""
    tree = HTMLParser(html)
    root = tree.body or tree.root
    rows, stats, found = apply_page(tree, url, recipe, recipe.max_items)
    health = assess(recipe, stats, found, len(rows))
    base_out = {"health_before": health, "thresholds": {"needs_review_below": REVIEW_THRESHOLD, "give_up_below": GIVE_UP}}
    page = extract(html, url)
    challenge = is_challenge(html, page)
    if challenge:
        return {**base_out, "status": "blocked", "changes": [], "proposed": None,
                "message": f"{CHALLENGE_WARNING} ({challenge}) Nothing was changed."}
    if health["healthy"]:
        return {**base_out, "status": "healthy", "changes": [], "proposed": None,
                "message": "The recipe still works on the current page. Nothing to repair."}

    changes: list[dict] = []
    work = recipe.model_copy(deep=True)
    group: Group | None = None
    item_collapsed = recipe.mode == "list" and (
        found == 0 or (recipe.baseline_items and found < 0.3 * recipe.baseline_items))
    if item_collapsed:
        group, score, _ = find_new_items(root, recipe, url)
        count_ok = group is not None and (found == 0 or group.n > found)
        if group is None or score < GIVE_UP or not count_ok:
            if found == 0:
                return {**base_out, "status": "gave_up", "changes": [], "proposed": None,
                        "message": "Quarri could not find a repeated list of items on the page that resembles the old one. "
                                   "The content may be gone, loaded by JavaScript, or behind a bot check. Nothing was changed."}
            group = None
        else:
            new_sel, quality = choose_item_selector(group.members, root)
            conf = round(min(score, 0.99) * (0.6 + 0.4 * quality), 2)
            changes.append({"field": "(items)", "old": recipe.item, "new": new_sel, "confidence": conf,
                            "needs_review": conf < REVIEW_THRESHOLD, "status": "healed",
                            "note": f"{group.n} items found", "old_examples": [], "new_examples": [node_text(group.members[0])[:100]]})
            work.item = new_sel
            work.item_fingerprint = make_fingerprint(group.members[0], None, node_text(group.members[0])[:100], levels=3)
            work.item_fingerprint.shape = shape_of(group.members[0])
            work.baseline_items = group.n
    rows2, stats2, found2 = apply_page(tree, url, work, work.max_items)
    health2 = assess(work, stats2, found2, len(rows2))
    scopes = [tree.root] if work.mode == "single" else sel_all(root, work.item)[:40]
    broken = [f for f, h in zip(work.fields, health2["fields"], strict=True)
              if h["status"] in ("missing", "collapsed", "pattern_changed", "empty")]
    claimed: set = set()
    # claim elements used by fields that still work so a broken field cannot steal them
    ok_names = {h["name"] for h in health2["fields"] if h["status"] == "ok"}
    for f in work.fields:
        if f.name in ok_names and f.extract == "text" and scopes:
            for s in scopes[:8]:
                for n in sel_all(s, f.selector)[:3]:
                    claimed.add((nid(n), "text"))
    for f in sorted(broken, key=lambda f: not f.required):
        if not scopes:
            break
        res = _heal_field(f, scopes, url, claimed)
        old_examples = list(f.examples[:3])
        if not res["found"]:
            changes.append({"field": f.name, "old": f.selector, "new": None, "confidence": res["confidence"],
                            "needs_review": True, "status": "not_found", "note": res["note"],
                            "old_examples": old_examples, "new_examples": []})
            continue
        idx = next(i for i, x in enumerate(work.fields) if x.name == f.name)
        work.fields[idx] = f.model_copy(update={
            "selector": res["selector"], "examples": res["examples"][:5], "baseline_fill": res["fill"],
            "fingerprint": make_fingerprint(res["element"], res["scope"], res["text"]),
        })
        changes.append({"field": f.name, "old": f.selector, "new": res["selector"], "confidence": res["confidence"],
                        "needs_review": res["confidence"] < REVIEW_THRESHOLD, "status": "healed", "note": res["note"],
                        "old_examples": old_examples, "new_examples": res["examples"][:3]})
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    for c in changes:
        if c["status"] == "healed":
            work.history.append(HistoryEntry(at=now, field=c["field"], old=c["old"] or "", new=c["new"], confidence=c["confidence"]))
    work.history = work.history[-MAX_HISTORY:]
    rows3, stats3, found3 = apply_page(tree, url, work, work.max_items)
    health3 = assess(work, stats3, found3, len(rows3))
    healed = [c for c in changes if c["status"] == "healed"]
    missing = [c for c in changes if c["status"] == "not_found"]
    if not healed:
        status = "gave_up"
        message = ("Nothing on the page resembles the broken fields closely enough to repair them. "
                   "The content may be gone from the page. Nothing was changed.")
    elif missing:
        status = "partial"
        message = (f"Repaired {len(healed)} part(s); could not find {', '.join(c['field'] for c in missing)} "
                   "(it may have been removed from the page). Review before accepting.")
    elif any(c["needs_review"] for c in healed):
        status = "needs_review"
        message = f"Proposed {len(healed)} repair(s), some with low confidence (below {REVIEW_THRESHOLD:.0%}). Check them before accepting."
    else:
        status = "healed"
        message = f"Proposed {len(healed)} repair(s) with high confidence. Review and accept to save them."
    return {**base_out, "status": status, "message": message, "changes": changes,
            "proposed": work.model_dump() if healed else None, "health_after": health3,
            "sample_rows": rows3[:5]}
