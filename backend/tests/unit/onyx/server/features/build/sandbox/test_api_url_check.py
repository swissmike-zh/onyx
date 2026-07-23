from unittest.mock import MagicMock, patch

import httpx
import pytest

from onyx.server.features.build.sandbox.util import api_url_check


@pytest.fixture(autouse=True)
def _reset_resolution_cache() -> None:
    api_url_check._resolved.clear()


def _response(status: int, json_body: object = None) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status
    if json_body is None:
        resp.json.side_effect = ValueError("not json")
    else:
        resp.json.return_value = json_body
    return resp


def _health_response() -> MagicMock:
    return _response(200, {"success": True, "message": "ok"})


def test_missing_api_prefix_resolves_to_corrected_url() -> None:
    def fake_get(url: str, **_: object) -> MagicMock:
        if url == "https://onyx.example/health":
            return _response(404)
        assert url == "https://onyx.example/api/health"
        return _health_response()

    with patch.object(api_url_check.httpx, "get", side_effect=fake_get):
        resolved = api_url_check.resolve_sandbox_api_url("https://onyx.example")

    assert resolved == "https://onyx.example/api"


def test_redirected_web_page_does_not_mask_missing_prefix() -> None:
    # An ingress that redirects the unprefixed /health to a login page still
    # answers 200 — the body, not the status, proves it isn't the API.
    def fake_get(url: str, **_: object) -> MagicMock:
        if url == "https://onyx.example/health":
            return _response(200, json_body=None)  # HTML login page
        assert url == "https://onyx.example/api/health"
        return _health_response()

    with patch.object(api_url_check.httpx, "get", side_effect=fake_get):
        resolved = api_url_check.resolve_sandbox_api_url("https://onyx.example")

    assert resolved == "https://onyx.example/api"


def test_correct_url_resolves_to_itself_and_caches() -> None:
    with patch.object(
        api_url_check.httpx, "get", return_value=_health_response()
    ) as probe:
        first = api_url_check.resolve_sandbox_api_url("http://api:8080")
        second = api_url_check.resolve_sandbox_api_url("http://api:8080")

    assert first == second == "http://api:8080"
    probe.assert_called_once()


def test_resolution_is_cached_per_url() -> None:
    def fake_get(url: str, **_: object) -> MagicMock:
        if url.startswith("https://bare.example"):
            return (
                _health_response()
                if url == "https://bare.example/api/health"
                else _response(404)
            )
        return _health_response()

    with patch.object(api_url_check.httpx, "get", side_effect=fake_get):
        assert (
            api_url_check.resolve_sandbox_api_url("https://bare.example")
            == "https://bare.example/api"
        )
        assert (
            api_url_check.resolve_sandbox_api_url("https://ok.example/api")
            == "https://ok.example/api"
        )


def test_auth_guarded_health_keeps_configured_url() -> None:
    with patch.object(api_url_check.httpx, "get", return_value=_response(403)):
        assert (
            api_url_check.resolve_sandbox_api_url("https://onyx.example/api")
            == "https://onyx.example/api"
        )


def test_unreachable_probe_keeps_configured_url() -> None:
    with patch.object(
        api_url_check.httpx,
        "get",
        side_effect=httpx.ConnectError("egress blocked"),
    ):
        assert (
            api_url_check.resolve_sandbox_api_url("https://onyx.example/api")
            == "https://onyx.example/api"
        )


def test_double_404_warns_and_keeps_configured_url() -> None:
    with patch.object(api_url_check.httpx, "get", return_value=_response(404)):
        assert (
            api_url_check.resolve_sandbox_api_url("https://onyx.example")
            == "https://onyx.example"
        )


def test_spa_catch_all_on_both_paths_keeps_configured_url() -> None:
    # A frontend catch-all answering 200 HTML for every path gives no
    # evidence either way — never rewrite on ambiguity.
    with patch.object(
        api_url_check.httpx, "get", return_value=_response(200, json_body=None)
    ):
        assert (
            api_url_check.resolve_sandbox_api_url("https://onyx.example")
            == "https://onyx.example"
        )
