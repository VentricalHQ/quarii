"""Use a website's own search: detect its search URL, run a query, return only the result links.

Detection sources (all published by the site itself): OpenSearch descriptions, schema.org
SearchAction in JSON-LD, and plain GET search forms. Results come from the site's normal HTML
search page, fetched politely (robots.txt respected, so a site that disallows /search is skipped).
"""

from __future__ import annotations

import re
from urllib.parse import parse_qsl, quote, quote_plus, urljoin, urlsplit, urlunsplit

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from .extract import extract, json_ld
from .fetcher import Fetcher, FetchError
from .guard import BlockedTarget, validate_url
from .render import Browser, BrowserUnavailable
from .strategy import CHALLENGE_WARNING, is_challenge, needs_browser

SEARCH_NAMES = {"q", "query", "s", "search", "keyword", "keywords", "term", "terms", "text", "k", "searchterm"}
CHROME_TAGS = {"nav", "header", "footer", "aside"}
CHROME_ROLES = {"navigation", "banner", "contentinfo", "complementary"}
PAGINATION_TEXT = {"next", "next page", "next »", "next ›", "›", "»", "older", "older posts", "more results"}
PARAM_KEYS = ("page", "p", "pg", "paged")
MIN_GROUP = 3
_READ_MORE = re.compile(r"^(continue reading|read more|read the full|learn more|view more)\b", re.IGNORECASE)
HEADING_TAGS = {"h1", "h2", "h3", "h4", "article"}
MAX_QUERY_LEN = 200


# ---- templates ---------------------------------------------------------------------------------
def clean_template(template: str) -> str | None:
    """Normalize a template to use {query}; drop other placeholders and empty params."""
    template = template.replace("{searchTerms}", "{query}").replace("{searchTerms?}", "{query}")
    template = re.sub(r"\{(?!query\})[^{}]*\}", "", template)
    if "{query}" not in template:
        return None
    head, sep, tail = template.partition("?")
    if sep:
        kept = [p for p in tail.split("&") if p and (not p.endswith("=") or "{query}" in p)]
        template = head + ("?" + "&".join(kept) if kept else "")
    return template


def build_search_url(template: str, query: str) -> str:
    query = query.strip()
    if not query or len(query) > MAX_QUERY_LEN:
        raise ValueError(f"query must be 1-{MAX_QUERY_LEN} characters")
    if "{query}" not in template:
        raise ValueError("template must contain {query}")
    head, sep, tail = template.partition("?")
    url = head.replace("{query}", quote(query, safe="")) + (
        sep + tail.replace("{query}", quote_plus(query)) if sep else ""
    )
    return validate_url(url)


# ---- detection ---------------------------------------------------------------------------------
def _from_search_action(tree: HTMLParser, base: str) -> list[dict]:
    found: list[dict] = []

    def walk(node):
        if isinstance(node, list):
            for item in node:
                walk(item)
        elif isinstance(node, dict):
            action = node.get("potentialAction")
            for act in action if isinstance(action, list) else [action]:
                if isinstance(act, dict) and act.get("@type") == "SearchAction":
                    target = act.get("target")
                    target = target.get("urlTemplate") if isinstance(target, dict) else target
                    if isinstance(target, str):
                        tpl = re.sub(r"\{[^{}]+\}", "{query}", urljoin(base, target))
                        tpl = clean_template(tpl)
                        if tpl:
                            found.append({"template": tpl, "source": "schema.org SearchAction", "label": "Site search"})
            for value in node.values():
                if isinstance(value, dict | list):
                    walk(value)

    walk(json_ld(tree))
    return found


def _from_forms(tree: HTMLParser, base: str) -> list[dict]:
    found: list[dict] = []
    for form in tree.css("form"):
        if (form.attributes.get("method") or "get").lower() != "get":
            continue
        if form.css_first('input[type="password"]'):
            continue
        search_name = None
        for inp in form.css("input"):
            typ = (inp.attributes.get("type") or "text").lower()
            name = inp.attributes.get("name")
            hint = f"{inp.attributes.get('placeholder', '')} {inp.attributes.get('aria-label', '')}".lower()
            if name and (typ == "search" or (typ == "text" and (name.lower() in SEARCH_NAMES or "search" in hint))):
                search_name = name
                break
        if not search_name:
            continue
        action = urljoin(base, form.attributes.get("action") or base)
        parts = urlsplit(action)
        params = [f"{quote(k)}={quote(v)}" for k, v in parse_qsl(parts.query, keep_blank_values=True)]
        for inp in form.css("input[name]"):
            name = inp.attributes["name"]
            typ = (inp.attributes.get("type") or "text").lower()
            if name == search_name:
                params.append(f"{quote(name)}={{query}}")
            elif typ == "hidden" and inp.attributes.get("value"):
                params.append(f"{quote(name)}={quote(inp.attributes['value'])}")
        template = urlunsplit((parts.scheme, parts.netloc, parts.path, "", "")) + "?" + "&".join(params)
        found.append({"template": template, "source": "search form", "label": "Search form"})
    return found


async def _from_opensearch(fetcher: Fetcher, tree: HTMLParser, base: str) -> list[dict]:
    found: list[dict] = []
    for link in tree.css('link[rel="search"]')[:2]:
        href = link.attributes.get("href")
        if not href or "opensearch" not in (link.attributes.get("type") or "").lower():
            continue
        try:
            res = await fetcher.fetch(urljoin(base, href), max_bytes=128 * 1024, min_interval=0.3)
        except Exception:  # noqa: BLE001 - detection is best effort
            res = None
        if res is None or res.status != 200:
            continue
        doc = HTMLParser(res.text)
        name_node = doc.css_first("shortname")
        label = (name_node.text().strip() if name_node else "") or "OpenSearch"
        for url in doc.css("url"):
            if (url.attributes.get("type") or "text/html") != "text/html":
                continue
            tpl = clean_template(url.attributes.get("template") or "")
            if tpl:
                found.append({"template": tpl, "source": "OpenSearch", "label": label})
    return found


async def find_search_endpoints(fetcher: Fetcher, url: str, html: str) -> list[dict]:
    tree = HTMLParser(html or "")
    found = await _from_opensearch(fetcher, tree, url)
    found += _from_search_action(tree, url)
    found += _from_forms(tree, url)
    unique: dict[str, dict] = {}
    for item in found:
        unique.setdefault(item["template"], item)
    return list(unique.values())


# ---- result extraction ------------------------------------------------------------------------
def _inside_content(node) -> bool:
    """True when node sits inside an <article> or <main>: its header/footer then belong to the content."""
    cur = node.parent
    for _ in range(30):
        if cur is None:
            return False
        if cur.tag in ("article", "main") or (cur.attributes.get("role") or "") == "main":
            return True
        cur = cur.parent
    return False


def _in_chrome(node) -> bool:
    cur = node.parent
    for _ in range(30):
        if cur is None:
            return False
        if (cur.tag in CHROME_TAGS or (cur.attributes.get("role") or "") in CHROME_ROLES) and not _inside_content(cur):
            return True
        cur = cur.parent
    return False


def _signature(node, url: str) -> tuple:
    chain = []
    cur = node.parent
    for _ in range(3):
        if cur is None:
            break
        # Only the first class token: later ones are often per-item (tag-foo, category-bar) and would make
        # every result look unique.
        tokens = (cur.attributes.get("class") or "").split()
        first = re.sub(r"\d+", "", tokens[0]) if tokens else ""
        chain.append(f"{cur.tag}.{first}")
        cur = cur.parent
    path = re.sub(r"\d+", "#", urlsplit(url).path).strip("/").split("/")
    return (tuple(chain), len(path), path[0] if path else "")


def _is_pagination(text: str) -> bool:
    t = text.strip().lower()
    return t in PAGINATION_TEXT or t.isdigit() or t in {"prev", "previous", "‹", "«"}


def _snippet(a, title: str) -> str:
    cur = a.parent
    for _ in range(4):
        if cur is None:
            break
        if cur.tag in ("li", "article", "tr", "section", "div"):
            text = " ".join((cur.text() or "").split())
            text = text.replace(title, "", 1).strip(" -–—|")
            return text[:300]
        cur = cur.parent
    return ""


def _terms(query: str) -> list[str]:
    return [w for w in re.findall(r"\w+", query.lower()) if len(w) >= 3]


def extract_results(html: str, base_url: str, search_url: str = "", query: str = "") -> list[dict]:
    """The result links on a search page: the best group of similar links outside the page chrome.

    Groups score by size and title length, then get a large boost when their titles/snippets contain
    the query words (sidebars and "popular posts" lists rarely do) and a smaller one for headings.
    """
    terms = _terms(query)
    tree = HTMLParser(html)
    candidates = []
    for a in tree.css("a[href]"):
        href = (a.attributes.get("href") or "").strip()
        if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")) or _in_chrome(a):
            continue
        url = urljoin(base_url, href).split("#", 1)[0]
        text = " ".join((a.text() or "").split())
        if len(text) < 12 or url in (search_url, base_url) or _is_pagination(text) or _READ_MORE.match(text):
            continue
        if urlsplit(url).scheme not in ("http", "https"):
            continue
        candidates.append((a, url, text))

    groups: dict[tuple, list] = {}
    for item in candidates:
        groups.setdefault(_signature(item[0], item[1]), []).append(item)
    best: list = []
    best_score = 0.0
    for members in groups.values():
        if len(members) < MIN_GROUP:
            continue
        score = len(members) * min(sum(len(m[2]) for m in members) / len(members), 80)
        if terms:
            matched = sum(
                1 for a, _, text in members if any(t in f"{text} {_snippet(a, text)}".lower() for t in terms)
            )
            score *= 1 + 3 * matched / len(members)
        headings = sum(1 for a, _, _ in members if a.parent is not None and a.parent.tag in HEADING_TAGS)
        if headings / len(members) > 0.5:
            score *= 1.5
        if score > best_score:
            best, best_score = members, score
    if not best:  # no clear repeated pattern: fall back to substantial links
        best = [c for c in candidates if len(c[2]) >= 25][:30]

    results, seen = [], set()
    for a, url, text in best:
        if url in seen:
            continue
        seen.add(url)
        results.append({"url": url, "title": text[:200], "snippet": _snippet(a, text)})
    return results


def next_page_url(html: str, current_url: str) -> str | None:
    tree = HTMLParser(html)
    for sel in ('link[rel="next"]', 'a[rel~="next"]'):
        node = tree.css_first(sel)
        if node and node.attributes.get("href"):
            return urljoin(current_url, node.attributes["href"])
    for a in tree.css("a[href]"):
        if " ".join((a.text() or "").split()).lower() in PAGINATION_TEXT and not _in_chrome(a):
            return urljoin(current_url, a.attributes["href"])
    parts = urlsplit(current_url)
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    for i, (k, v) in enumerate(pairs):
        if k in PARAM_KEYS and v.isdigit():
            pairs[i] = (k, str(int(v) + 1))
            return urlunsplit(parts._replace(query="&".join(f"{quote(a)}={quote(b)}" for a, b in pairs)))
    return None


# ---- running a search -------------------------------------------------------------------------
async def run_search(
    fetcher: Fetcher,
    browser: Browser | None,
    template: str,
    query: str,
    *,
    max_pages: int = 2,
    max_results: int = 50,
    render: str = "auto",
    delay: float = 2.0,
) -> dict:
    start = build_search_url(template, query)
    url, visited = start, set()
    results: list[dict] = []
    seen: set[str] = set()
    pages: list[dict] = []
    warnings: list[str] = []

    for index in range(max(1, min(max_pages, 5))):
        visited.add(url)
        res = await fetcher.fetch(url, min_interval=delay)
        if "html" not in res.content_type.lower() and res.content_type:
            raise FetchError("the search page did not return HTML")
        html, final, method = res.text, res.final_url, "static"
        found = extract_results(html, final, url, query)
        challenge = is_challenge(html, extract(html, final)) if len(found) < MIN_GROUP else None
        if challenge:  # report it; never try to get past a bot check
            warnings.append(f"{CHALLENGE_WARNING} ({challenge})")
            pages.append({"url": final, "found": 0, "method": method})
            break
        if browser and render != "never":
            reason = "forced" if render == "always" else (
                needs_browser(html, extract(html, final)) if len(found) < MIN_GROUP else None)
            if reason:
                try:
                    out = await browser.render(final)
                    html, final, method = out.html, out.final_url, "browser"
                    found = extract_results(html, final, url, query)
                except (BrowserUnavailable, FetchError, BlockedTarget) as exc:
                    warnings.append(f"browser render skipped: {exc}")
        new = [r for r in found if r["url"] not in seen]
        pages.append({"url": final, "found": len(new), "method": method})
        if not new:
            break
        for r in new:
            seen.add(r["url"])
            results.append({**r, "page": index + 1})
        if len(results) >= max_results:
            break
        nxt = next_page_url(html, final)
        if not nxt or nxt in visited:
            break
        try:
            url = validate_url(nxt)
        except BlockedTarget:
            break
    if not results:
        warnings.append("no result links were found; the site may build results with JavaScript or use a different layout")
    return {"search_url": start, "results": results[:max_results], "pages": pages, "warnings": warnings}

