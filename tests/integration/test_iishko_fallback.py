import json
from threading import Event

import anyio
import httpx
import pytest

from translation_service.core.config import Settings
from translation_service.core.errors import (
    AnnotationFailedError,
    AnnotationTimeoutError,
    AnnotatorUnavailableError,
    InvalidAnnotatorParamsError,
)
from translation_service.domain.annotation import ProviderAnnotationRequest
from translation_service.main import create_app
from translation_service.providers.iishko import IishkoProvider, configured_models

SOURCE = "Library hours"
REQUEST = ProviderAnnotationRequest(text=SOURCE, params={})


def completion(text: str) -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"content": text}}]})


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("path", "options", "answer", "field", "expected"),
    [
        ("title", {}, "Library hours", "title", SOURCE),
        ("annotate", {}, "It is open. Come in.", "annotation", "It is open. Come in."),
        ("content", {}, '{"discard":[]}', "content", SOURCE),
        (
            "translate",
            {"translator": "iishko", "target_language": "ru"},
            "Часы",
            "translation",
            "Часы",
        ),
    ],
)
async def test_iishko_uses_configured_order(
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    options: dict[str, str],
    answer: str,
    field: str,
    expected: str,
) -> None:
    monkeypatch.setenv("IISHKO_MODEL", " first, second, ,first, third, fourth, fifth ")
    calls = []

    def upstream(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        model = body.pop("model")
        calls.append((model, body))
        if model == "first":
            raise httpx.ConnectError("unavailable")
        if model == "second":
            return httpx.Response(400, json={"error": {"code": "model_not_found"}})
        if model == "third":
            return httpx.Response(429)
        return completion(answer)

    monkeypatch.setattr(httpx.Client, "send", lambda self, request, **kwargs: upstream(request))
    app = create_app(settings=Settings(iishko_api_key="test-key", default_annotator="iishko"))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(f"/v1/{path}", json={"text": SOURCE, **options})
    assert response.status_code == 200
    assert response.json()[field] == expected
    assert response.json()["metadata"]["model"] == "fourth"
    assert response.json()["metadata"]["fallback_used"] is True
    assert [model for model, _ in calls] == ["first", "second", "third", "fourth"]
    assert all(body == calls[0][1] for _, body in calls)


@pytest.mark.parametrize(
    ("status", "code", "params", "error", "models"),
    [
        (401, "", {}, AnnotatorUnavailableError, ["a"]),
        (403, "", {}, AnnotatorUnavailableError, ["a"]),
        (403, "token_model_not_allowed", {}, AnnotatorUnavailableError, ["a", "b"]),
        (403, "token_model_not_allowed", {"model": "x"}, InvalidAnnotatorParamsError, ["x"]),
        (429, "insufficient_quota", {}, AnnotatorUnavailableError, ["a"]),
        (400, "Arrearage", {}, AnnotatorUnavailableError, ["a"]),
        (400, "invalid_request", {}, AnnotationFailedError, ["a"]),
        (200, "", {}, AnnotationFailedError, ["a"]),
        (503, "", {"model": "chosen"}, AnnotatorUnavailableError, ["chosen"]),
        (404, "", {"model": "chosen"}, InvalidAnnotatorParamsError, ["chosen"]),
        (404, "", {}, AnnotatorUnavailableError, ["a", "b"]),
        (503, "", {}, AnnotatorUnavailableError, ["a", "b"]),
        (408, "", {}, AnnotationTimeoutError, ["a", "b"]),
    ],
)
def test_iishko_stops_on_permanent_errors_or_exhaustion(
    status: int, code: str, params: dict[str, str], error: type[Exception], models: list[str]
) -> None:
    calls = []

    def upstream(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content)["model"])
        return httpx.Response(status, json={"error": {"code": code}})

    provider = IishkoProvider(
        api_key="key",
        base_url="https://test",
        model="a,b",
        timeout_seconds=1,
        transport=httpx.MockTransport(upstream),
    )
    with pytest.raises(error):
        provider.annotate(ProviderAnnotationRequest(text=SOURCE, params=params))
    assert calls == models


def test_iishko_reserves_time_for_next_model() -> None:
    calls = []

    def upstream(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content)["model"])
        if len(calls) == 1:
            assert 0 < request.extensions["timeout"]["read"] < 10
            raise httpx.ReadTimeout("timeout")
        return completion("First. Second.")

    provider = IishkoProvider(
        api_key="key",
        base_url="https://test",
        model="a,b",
        timeout_seconds=10,
        transport=httpx.MockTransport(upstream),
    )
    assert provider.annotate(REQUEST).annotation == "First. Second."
    assert calls == ["a", "b"]


def test_iishko_stops_at_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = iter([0.0, 0.01, 0.03])
    monkeypatch.setattr("translation_service.providers.iishko.monotonic", lambda: next(clock))
    calls = []

    def upstream(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content)["model"])
        return httpx.Response(503)

    provider = IishkoProvider(
        api_key="key",
        base_url="https://test",
        model="a,b",
        timeout_seconds=0.02,
        transport=httpx.MockTransport(upstream),
    )
    with pytest.raises(AnnotationTimeoutError):
        provider.annotate(REQUEST)
    assert calls == ["a"]


@pytest.mark.parametrize("value", [" , ", "a," + "x" * 201, "a,b\nc"])
def test_invalid_configured_models(value: str) -> None:
    with pytest.raises(ValueError, match="IISHKO_MODEL"):
        configured_models(value)


@pytest.mark.anyio
async def test_cancelled_operation_does_not_send_another_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = Event()
    calls = []

    def upstream(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content)["model"])
        assert release.wait(2)
        return httpx.Response(503)

    monkeypatch.setattr(httpx.Client, "send", lambda self, request, **kwargs: upstream(request))
    app = create_app(
        settings=Settings(
            iishko_api_key="test-key",
            iishko_model="a,b",
            annotation_timeout_seconds=0.15,
            max_concurrent_operations=1,
        )
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        try:
            response = await client.post("/v1/title", json={"text": SOURCE, "annotator": "iishko"})
            assert response.status_code == 504
        finally:
            release.set()
    # With one worker slot, this returns only after the abandoned worker exits.
    with anyio.fail_after(2):
        await app.state.workers.run(lambda: None)
    assert calls == ["a"]


@pytest.mark.anyio
async def test_content_reports_models_across_batches(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []

    def upstream(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content)["model"])
        if len(calls) == 2:
            return httpx.Response(503)
        return completion('{"discard":[]}')

    monkeypatch.setattr(httpx.Client, "send", lambda self, request, **kwargs: upstream(request))
    app = create_app(settings=Settings(iishko_api_key="key", iishko_model="first,backup"))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/content", json={"text": "a" * 17000, "annotator": "iishko"}
        )
    assert response.status_code == 200
    assert calls == ["first", "first", "backup", "first"]
    metadata = response.json()["metadata"]
    assert metadata["model"] is None
    assert metadata["models"] == ["first", "backup"]
    assert metadata["fallback_used"] is True


@pytest.mark.anyio
async def test_title_reports_final_model_after_format_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = []

    def upstream(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content)["model"])
        if len(calls) == 1:
            return completion("Bad\nformat")
        if len(calls) == 2:
            return httpx.Response(429)
        return httpx.Response(
            200,
            json={
                "model": "backup-2026",
                "choices": [{"message": {"content": "Library hours"}}],
            },
        )

    monkeypatch.setattr(httpx.Client, "send", lambda self, request, **kwargs: upstream(request))
    app = create_app(settings=Settings(iishko_api_key="key", iishko_model="first,backup"))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post("/v1/title", json={"text": SOURCE, "annotator": "iishko"})
    assert calls == ["first", "first", "backup"]
    assert response.status_code == 200
    metadata = response.json()["metadata"]
    assert metadata["model"] == "backup-2026"
    assert metadata["fallback_used"] is True


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("reported", "expected"),
    [("first-2026", "first-2026"), ("  ", "first"), ("/private/models/name", "first")],
)
async def test_model_alias_is_not_a_fallback(
    monkeypatch: pytest.MonkeyPatch,
    reported: str,
    expected: str,
) -> None:
    def upstream(self: httpx.Client, request: httpx.Request, **kwargs: object) -> httpx.Response:
        assert json.loads(request.content)["model"] == "first"
        return httpx.Response(
            200,
            json={
                "model": reported,
                "choices": [{"message": {"content": "Library hours"}}],
            },
        )

    monkeypatch.setattr(httpx.Client, "send", upstream)
    app = create_app(settings=Settings(iishko_api_key="key", iishko_model="first,backup"))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post("/v1/title", json={"text": SOURCE, "annotator": "iishko"})
    assert response.status_code == 200
    assert response.json()["metadata"]["model"] == expected
    assert response.json()["metadata"]["fallback_used"] is False
