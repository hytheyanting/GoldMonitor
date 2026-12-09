from types import SimpleNamespace

import pytest


def test_default_registry_exposes_expected_sources_and_dynamic_fetchers():
    from goldmonitor.market_clients import build_default_registry

    calls = []
    registry = build_default_registry(
        fetch_sina_gold=lambda: calls.append("sina_gold") or ({"close": 1}, ""),
        fetch_gold_api=lambda: (None, "failed"),
        fetch_sina_forex=lambda: (7.2, ""),
        fetch_frankfurter_forex=lambda: (None, "failed"),
    )

    assert [item.key for item in registry.category_adapters("gold")] == [
        "sina_gold", "gold_api",
    ]
    assert registry.get("sina_gold").fetch().value == {"close": 1}
    assert calls == ["sina_gold"]


def test_http_result_records_source_health():
    from goldmonitor.market_adapters import AdapterFetchResult
    from goldmonitor.market_clients import fetch_http_result

    health = []
    result = fetch_http_result(
        "https://example.test",
        "测试源",
        lambda payload: payload,
        category="gold",
        timeout=4,
        proxies={},
        requests_module=SimpleNamespace(),
        fetcher=lambda *args, **kwargs: AdapterFetchResult(value={"close": 2300}, started_at=12.0),
        record_health=lambda *args, **kwargs: health.append((args, kwargs)),
    )

    assert result.value["close"] == 2300
    assert health == [(('测试源', 'gold', True, '', 12.0), {})]


@pytest.mark.parametrize(
    ("gdelt_fails", "rss_fails", "expected_titles"),
    [
        (False, False, ["GDELT", "Fed rate decision"]),
        (True, False, ["Fed rate decision"]),
        (True, True, None),
    ],
)
def test_news_fetch_keeps_successful_feeds_when_one_feed_fails(
    gdelt_fails, rss_fails, expected_titles,
):
    from goldmonitor.market_clients import fetch_gold_news
    from goldmonitor.news import parse_rss_items

    class Response:
        def __init__(self, payload=None, content=b"", failed=False):
            self.payload = payload
            self.content = content
            self.text = content.decode("iso-8859-1")
            self.failed = failed

        def raise_for_status(self):
            if self.failed:
                raise OSError("failed")

        def json(self):
            return self.payload

    responses = {
        "gdelt": Response(payload={"articles": []}),
        "good": Response(
            content=(
                b"\xef\xbb\xbf<?xml version='1.0' encoding='UTF-8'?>"
                b"<rss><channel><item><title>Fed rate decision</title>"
                b"<link>https://example.test/decision</link></item></channel></rss>"
            ),
            failed=rss_fails,
        ),
        "bad": Response(failed=True),
    }
    attempted = []

    def request_get(url, **kwargs):
        attempted.append(url)
        if url == "gdelt" and gdelt_fails:
            raise TimeoutError("GDELT timeout")
        return responses[url]

    options = dict(
        request_get=request_get,
        gdelt_url="gdelt",
        rss_sources=[
            {"url": "good", "name": "正常源", "kind": "market"},
            {"url": "bad", "name": "异常源", "kind": "market"},
        ],
        parse_gdelt=lambda payload: [{"title": "GDELT"}],
        parse_rss=parse_rss_items,
        normalize=lambda values: values,
        timeout=4,
        proxies={},
    )

    if expected_titles is None:
        with pytest.raises(TimeoutError, match="GDELT timeout"):
            fetch_gold_news(**options)
    else:
        assert [item["title"] for item in fetch_gold_news(**options)] == expected_titles
    assert attempted == ["gdelt", "good", "bad"]
