"""HTML fixtures for recipe tests: one shop page in several layouts (before / after a redesign)."""

from __future__ import annotations

NAMES = ["Blue Widget", "Red Gadget", "Green Gizmo", "Yellow Doohickey", "Purple Thingamajig", "Orange Contraption"]
PRICES = ["19.99", "5.50", "120.00", "7.25", "64.10", "9.99"]
DATES = ["Jan 5, 2024", "Feb 11, 2024", "Mar 3, 2024", "Apr 20, 2024", "May 9, 2024", "Jun 30, 2024"]
STOCK = ["In stock", "Low stock", "In stock", "Sold out", "In stock", "Low stock"]

NAV = ('<header><nav><ul><li><a href="/">Home</a></li><li><a href="/about">About us</a></li>'
       '<li><a href="/contact">Contact</a></li></ul></nav></header>')
FOOT = '<footer><ul><li><a href="/terms">Terms of service</a></li><li><a href="/privacy">Privacy</a></li></ul></footer>'
PAGER = '<ul class="pager"><li class="next"><a href="/shop?page=2">Next</a></li></ul>'


def _doc(body: str, title: str = "Widget Shop") -> str:
    return f"<html><head><title>{title}</title></head><body>{NAV}<main>{body}</main>{FOOT}</body></html>"


def before(n: int = 6, pager: bool = True) -> str:
    items = "".join(
        f'<li class="product-card" data-sku="sku-{i}"><a class="product-link" href="/p/{i}">'
        f'<img class="thumb" src="/img/{i}.jpg" alt=""></a>'
        f'<h3 class="product-title"><a href="/p/{i}">{NAMES[i]}</a></h3>'
        f'<span class="price">${PRICES[i]}</span><span class="stock">{STOCK[i]}</span>'
        f'<time datetime="2024-0{i + 1}-05">{DATES[i]}</time></li>'
        for i in range(n)
    )
    return _doc(f'<ul class="product-list">{items}</ul>{PAGER if pager else ""}')


def renamed(n: int = 6) -> str:
    """Classes renamed (including hashed CSS-module names); same structure."""
    items = "".join(
        f'<li class="item-tile css-1x2y3z" data-sku="sku-{i}"><a class="_a1b2c" href="/p/{i}">'
        f'<img class="pic" src="/img/{i}.jpg" alt=""></a>'
        f'<h3 class="item-name css-9k8j7h"><a href="/p/{i}">{NAMES[i]}</a></h3>'
        f'<span class="item-cost">${PRICES[i]}</span><span class="availability">{STOCK[i]}</span>'
        f'<time datetime="2024-0{i + 1}-05">{DATES[i]}</time></li>'
        for i in range(n)
    )
    return _doc(f'<ul class="grid-x">{items}</ul>{PAGER}')


def wrapped(n: int = 6) -> str:
    """Wrapper divs added around and inside each item, plus renamed classes."""
    items = "".join(
        f'<div class="col"><article class="card"><div class="card__media"><a href="/p/{i}">'
        f'<img src="/img/{i}.jpg" alt=""></a></div><div class="card__body">'
        f'<h3 class="card__title"><a href="/p/{i}">{NAMES[i]}</a></h3>'
        f'<div class="meta"><span class="card__price">${PRICES[i]}</span>'
        f'<span class="card__stock">{STOCK[i]}</span></div>'
        f'<time datetime="2024-0{i + 1}-05">{DATES[i]}</time></div></article></div>'
        for i in range(n)
    )
    return _doc(f'<section class="catalog"><div class="row">{items}</div></section>{PAGER}')


def reordered(n: int = 6) -> str:
    """Same classes as `before`, but the fields come in a different order and extra badges were added."""
    items = "".join(
        f'<li class="product-card" data-sku="sku-{i}"><span class="badge">New</span>'
        f'<time datetime="2024-0{i + 1}-05">{DATES[i]}</time><span class="stock">{STOCK[i]}</span>'
        f'<span class="price">${PRICES[i]}</span>'
        f'<h3 class="product-title"><a href="/p/{i}">{NAMES[i]}</a></h3>'
        f'<a class="product-link" href="/p/{i}"><img class="thumb" src="/img/{i}.jpg" alt=""></a></li>'
        for i in range(n)
    )
    return _doc(f'<ul class="product-list">{items}</ul>{PAGER}')


def no_prices(n: int = 6) -> str:
    """The layout changed AND prices are gone from the page entirely (content, not just markup)."""
    items = "".join(
        f'<div class="tile"><a href="/p/{i}"><img src="/img/{i}.jpg" alt=""></a>'
        f'<h3 class="tile-name"><a href="/p/{i}">{NAMES[i]}</a></h3>'
        f'<span class="tile-note">{STOCK[i]}</span>'
        f'<time datetime="2024-0{i + 1}-05">{DATES[i]}</time></div>'
        for i in range(n)
    )
    return _doc(f'<div class="tiles">{items}</div>')


def article() -> str:
    """A page with no list at all (the shop was replaced by a long article)."""
    paras = "".join(f"<p>{'Some long paragraph of prose about something unrelated. ' * 4}</p>" for _ in range(4))
    return _doc(f"<h1>We are closed</h1>{paras}", title="Closed")


def page2() -> str:
    items = "".join(
        f'<li class="product-card"><a class="product-link" href="/p/{i + 10}"><img class="thumb" src="/img/{i + 10}.jpg" alt=""></a>'
        f'<h3 class="product-title"><a href="/p/{i + 10}">{NAMES[i]} Two</a></h3>'
        f'<span class="price">${PRICES[i]}</span><span class="stock">{STOCK[i]}</span>'
        f'<time datetime="2024-0{i + 1}-05">{DATES[i]}</time></li>'
        for i in range(6)
    )
    return _doc(f'<ul class="product-list">{items}</ul>')


def redesign(n: int = 6) -> str:
    """Everything at once: renamed + hashed classes, wrapper divs, reordered fields, a decoy old price."""
    items = "".join(
        f'<div class="grid__cell"><div class="css-7q8w9e tile"><div class="tile__top">'
        f'<span class="tile__flag">Sale</span><span class="tile__was">was $99.00</span></div>'
        f'<span class="tile__stock">{STOCK[i]}</span><span class="tile__price">${PRICES[i]}</span>'
        f'<h3 class="tile__name"><a href="/p/{i}">{NAMES[i]}</a></h3>'
        f'<time datetime="2024-0{i + 1}-05">{DATES[i]}</time>'
        f'<a class="tile__img" href="/p/{i}"><img src="/img/{i}.jpg" alt=""></a></div></div>'
        for i in range(n)
    )
    return _doc(f'<div class="grid">{items}</div>{PAGER}')
