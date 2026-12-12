import asyncio

import pytest

from quarri.crawler import CrawlSpec
from quarri.jobs import JobManager, QueueFull
from quarri.strategy import needs_browser

from .conftest import make_fetcher, page, site

pytestmark = pytest.mark.anyio


async def collect(job):
    return [(t, d) async for item in job.stream(0) if item for (_, t, d) in [item]]


async def test_job_runs_and_streams_to_finish():
    fetcher = make_fetcher(site({"/": page("Home")}))
    mgr = JobManager(fetcher, None)
    job = mgr.create(CrawlSpec(seeds=["https://example.com/"], max_depth=0, delay=0.2))
    events = await asyncio.wait_for(collect(job), timeout=10)
    types = [t for t, _ in events]
    assert types[0] == "started" and types[-1] == "finished" and "page" in types
    assert job.state == "done"


async def test_cancel_job():
    import httpx

    async def slow(req):
        await asyncio.sleep(0.3)
        return httpx.Response(404)

    client = httpx.AsyncClient(transport=httpx.MockTransport(slow))
    from quarri.fetcher import Fetcher

    mgr = JobManager(Fetcher(client, min_interval=0), None)
    spec = CrawlSpec(seeds=["https://example.com/"], max_depth=3, max_seconds=60, delay=0.2)
    job = mgr.create(spec)
    await asyncio.sleep(0.1)
    assert mgr.cancel(job.id)
    await asyncio.wait_for(collect(job), timeout=10)
    assert job.state == "cancelled"
    assert not mgr.cancel(job.id)


async def test_queue_limit():
    fetcher = make_fetcher(site({"/": page("Home")}))
    mgr = JobManager(fetcher, None)
    with pytest.raises(QueueFull):
        for _ in range(20):
            mgr.create(CrawlSpec(seeds=["https://example.com/"], delay=0.2))


def test_strategy_static_page_needs_no_browser():
    html = page("Doc")
    from quarri.extract import extract

    assert needs_browser(html, extract(html, "https://example.com/")) is None


def test_strategy_detects_empty_app_shell():
    html = '<html><body><div id="root"></div><script src="/app.js"></script></body></html>'
    from quarri.extract import extract

    assert needs_browser(html, extract(html, "https://example.com/")) == "empty app shell"


def test_strategy_next_data_is_enough():
    html = '<html><body><div id="__next"></div><script id="__NEXT_DATA__" type="application/json">{"a":1}</script></body></html>'
    from quarri.extract import extract

    assert needs_browser(html, extract(html, "https://example.com/")) is None


def test_strategy_thin_page_with_scripts_renders():
    from quarri.extract import extract

    html = "<html><body><h1>Quotes</h1><script src='/jquery.js'></script><script>var data=[1,2]</script></body></html>"
    assert needs_browser(html, extract(html, "https://example.com/")) == "little text and the page runs scripts"


def test_strategy_thin_page_without_scripts_stays_static():
    from quarri.extract import extract

    html = "<html><body><h1>Example Domain</h1><p>Short.</p></body></html>"
    assert needs_browser(html, extract(html, "https://example.com/")) is None
