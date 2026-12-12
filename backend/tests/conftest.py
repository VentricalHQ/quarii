import httpx
import pytest

from quarri.fetcher import Fetcher


@pytest.fixture
def anyio_backend():
    return "asyncio"


def make_fetcher(handler, min_interval=0.0):
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False)
    return Fetcher(client, min_interval=min_interval)


def page(title, body="", links=()):
    anchors = "".join(f'<a href="{h}">{t}</a>' for h, t in links)
    text = body or ("This is a reasonably long paragraph of body text for the page. " * 6)
    return (
        f"<html lang='en'><head><title>{title}</title></head>"
        f"<body><h1>{title}</h1><p>{text}</p>{anchors}</body></html>"
    )


def site(pages: dict[str, str], robots: str | None = None):
    """A mock site: path -> html. Unknown paths 404."""

    def handler(req: httpx.Request) -> httpx.Response:
        path = req.url.path + (f"?{req.url.query.decode()}" if req.url.query else "")
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text=robots) if robots is not None else httpx.Response(404)
        if path in pages:
            return httpx.Response(200, text=pages[path], headers={"content-type": "text/html"})
        if req.url.path in pages:
            return httpx.Response(200, text=pages[req.url.path], headers={"content-type": "text/html"})
        return httpx.Response(404)

    return handler
