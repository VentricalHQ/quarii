from quarri.extract import extract

from .test_fetcher import PAGE


def test_extract_structure():
    out = extract(PAGE, "https://example.com/")
    assert out["title"] == "Hello"
    assert out["description"] == "A page"
    assert out["language"] == "en"
    assert out["json_ld"] == [{"@type": "Article", "headline": "Hello"}]
    assert out["tables"] == [[["a", "b"], ["1", "2"]]]
    internal = {l["url"]: l["internal"] for l in out["links"]}
    assert internal["https://example.com/about"] is True
    assert internal["https://other.example/x"] is False
