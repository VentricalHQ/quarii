import pytest

from quarri.guard import BlockedTarget, ip_is_public, resolve_public, validate_url


@pytest.mark.parametrize(
    "ip",
    [
        "127.0.0.1", "10.1.2.3", "172.16.0.5", "192.168.1.1", "169.254.169.254",
        "100.64.0.1", "0.0.0.0", "::1", "fe80::1", "fc00::1", "::ffff:127.0.0.1",
        "64:ff9b::7f00:1", "2002:7f00:1::1", "224.0.0.1",
    ],
)
def test_private_addresses_are_not_public(ip):
    assert not ip_is_public(ip)


@pytest.mark.parametrize("ip", ["8.8.8.8", "1.1.1.1", "93.184.216.34", "2606:4700:4700::1111"])
def test_public_addresses_are_public(ip):
    assert ip_is_public(ip)


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "ftp://example.com/",
        "gopher://example.com/",
        "http://127.0.0.1/",
        "http://localhost/",
        "http://foo.localhost/",
        "http://169.254.169.254/latest/meta-data/",
        "http://metadata.google.internal/",
        "http://[::1]/",
        "http://2130706433/",
        "http://0x7f.0.0.1/",
        "http://user:pass@example.com/",
        "http://example.com:22/",
        "http://example.com:5432/",
        "http:///nohost",
        "not a url",
    ],
)
def test_validate_url_blocks(url):
    with pytest.raises(BlockedTarget):
        validate_url(url)


@pytest.mark.parametrize("url", ["https://example.com/a?b=1", "http://example.com:8080/", "HTTPS://Example.com"])
def test_validate_url_allows(url):
    assert validate_url(url)


@pytest.mark.anyio
@pytest.mark.parametrize("anyio_backend", ["asyncio"])
async def test_resolve_public_blocks_loopback(anyio_backend):
    with pytest.raises(BlockedTarget):
        await resolve_public("127.0.0.1")
