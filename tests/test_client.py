import httpx
import pytest

from pairwatch.client import BATCH_SIZE, DexscreenerClient, DexscreenerError, batches

from .conftest import load


def client_for(handler, **options):
    waits: list[float] = []
    client = DexscreenerClient(
        base_url="https://api.test", transport=httpx.MockTransport(handler), sleep=waits.append,
        **options,
    )
    return client, waits


def test_fetches_pairs_for_a_batch_of_tokens():
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        return httpx.Response(200, json=load("pairs.json"))

    client, waits = client_for(handler)
    pairs, skipped = client.pairs_for_tokens("solana", ["aaa", "bbb"])
    assert seen == ["/tokens/v1/solana/aaa,bbb"]
    assert len(pairs) == 8 and skipped == 0
    assert waits == []


def test_reads_both_discovery_feeds():
    def handler(request: httpx.Request) -> httpx.Response:
        name = "profiles.json" if "profiles" in request.url.path else "boosts.json"
        return httpx.Response(200, json=load(name))

    client, _ = client_for(handler)
    assert len(client.latest_profiles()[0]) == 8
    assert len(client.latest_boosts()[0]) == 6


def test_retries_a_server_error_then_succeeds():
    answers = [httpx.Response(502), httpx.Response(503), httpx.Response(200, json=[])]
    client, waits = client_for(lambda request: answers.pop(0))
    assert client.latest_profiles() == ([], 0)
    assert waits == [1.0, 2.0]  # backing off between attempts


def test_a_rate_limit_waits_as_long_as_the_server_asks():
    answers = [httpx.Response(429, headers={"Retry-After": "7"}), httpx.Response(200, json=[])]
    client, waits = client_for(lambda request: answers.pop(0))
    client.latest_boosts()
    assert waits == [7.0]


def test_a_huge_retry_after_is_capped():
    answers = [httpx.Response(429, headers={"Retry-After": "86400"}), httpx.Response(200, json=[])]
    client, waits = client_for(lambda request: answers.pop(0), max_wait=30.0)
    client.latest_boosts()
    assert waits == [30.0]


def test_gives_up_after_the_last_attempt():
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(500)

    client, waits = client_for(handler, max_attempts=3)
    with pytest.raises(DexscreenerError) as caught:
        client.latest_profiles()
    assert caught.value.status == 500
    assert calls == 3 and len(waits) == 2


def test_a_client_error_is_not_retried():
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(404, json={"error": "no such thing"})

    client, waits = client_for(handler)
    with pytest.raises(DexscreenerError) as caught:
        client.latest_profiles()
    assert caught.value.status == 404
    assert calls == 1 and waits == []


def test_a_dropped_connection_is_retried():
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ConnectError("connection reset")
        return httpx.Response(200, json=[])

    client, waits = client_for(handler)
    assert client.latest_profiles() == ([], 0)
    assert calls == 2 and waits == [1.0]


def test_a_reply_that_is_not_json_is_an_error():
    client, _ = client_for(lambda request: httpx.Response(200, text="<html>busy</html>"))
    with pytest.raises(DexscreenerError, match="not JSON"):
        client.latest_profiles()


def test_no_addresses_means_no_request():
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request expected")

    client, _ = client_for(handler)
    assert client.pairs_for_tokens("solana", []) == ([], 0)


def test_too_many_addresses_in_one_call_is_refused():
    client, _ = client_for(lambda request: httpx.Response(200, json=[]))
    with pytest.raises(ValueError):
        client.pairs_for_tokens("solana", [f"a{i}" for i in range(BATCH_SIZE + 1)])


@pytest.mark.parametrize("address", ["../../admin", "a/b", "a?x=1", "a b", ""])
def test_an_address_cannot_rewrite_the_url(address):
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request expected")

    client, _ = client_for(handler)
    with pytest.raises(ValueError):
        client.pairs_for_tokens("solana", [address])


def test_batches_split_at_thirty_and_drop_repeats():
    addresses = [f"a{i}" for i in range(65)] + ["a0", "a1"]
    groups = batches(addresses)
    assert [len(g) for g in groups] == [30, 30, 5]
    assert sum(groups, []) == [f"a{i}" for i in range(65)]
