"""Provision-time resolution of SANDBOX_API_SERVER_URL.

SANDBOX_API_SERVER_URL is the full base URL a sandbox client uses, any API
path prefix included. The classic misconfiguration is a public URL without
its /api prefix (an ingress artifact the app can't know statically), which
fails far from the cause: every LLM-gateway and onyx-cli call inside the
sandbox 404s. Instead of failing, probe once per process and use the
evidence-corrected URL.
"""

import threading

import httpx

from onyx.utils.logger import setup_logger

logger = setup_logger()

_PROBE_TIMEOUT_SECONDS = 5.0

_resolved: dict[str, str] = {}
_resolved_lock = threading.Lock()


def _probe_health(base_url: str) -> httpx.Response | None:
    """Response of GET {base_url}/health, or None when unreachable."""
    try:
        return httpx.get(
            f"{base_url}/health",
            timeout=_PROBE_TIMEOUT_SECONDS,
            follow_redirects=True,
        )
    except httpx.HTTPError:
        return None


def _is_health_response(response: httpx.Response) -> bool:
    """True only for the API server's real /health payload (StatusResponse).

    Status code alone is not enough: an ingress can redirect the unprefixed
    path to a login/web page that answers 200, which would mask the missing
    /api prefix.
    """
    if response.status_code != 200:
        return False
    try:
        body = response.json()
    except ValueError:
        return False
    return isinstance(body, dict) and body.get("success") is True


def resolve_sandbox_api_url(api_server_url: str) -> str:
    """Return the sandbox-facing API base URL, evidence-corrected.

    Evidence-based, never shape-guessing: switches to {url}/api only when
    {url}/health does not serve the API health payload while {url}/api/health
    does. Ambiguous or unreachable probes (egress quirks, hairpin NAT,
    WAF-guarded health) log a warning and fall back to the configured value —
    this resolution must never break a working deployment.

    Probes at most once per process per URL; consumers on hot paths (per-turn
    gateway config builds) hit the cache. Restart the api server to
    re-resolve after fixing network/ingress state.
    """
    cached = _resolved.get(api_server_url)
    if cached is not None:
        return cached
    with _resolved_lock:
        cached = _resolved.get(api_server_url)
        if cached is not None:
            return cached
        resolved = _resolve(api_server_url)
        _resolved[api_server_url] = resolved
        return resolved


def _resolve(api_server_url: str) -> str:
    base = api_server_url.rstrip("/")
    response = _probe_health(base)
    if response is None:
        logger.warning(
            "Could not probe %s/health to resolve SANDBOX_API_SERVER_URL; "
            "using the configured value as-is",
            base,
        )
        return api_server_url
    if _is_health_response(response):
        return api_server_url
    # 404s and 2xx responses that are not the health payload (an ingress
    # serving a login/web page for the unprefixed path) both suggest a
    # missing prefix. Anything else (401/403/5xx) is ambiguous — a WAF may
    # guard /health — so keep the configured value rather than risk breaking
    # a working deployment.
    if response.status_code != 404 and not (200 <= response.status_code < 300):
        return api_server_url

    prefixed = f"{base}/api"
    prefixed_response = _probe_health(prefixed)
    if prefixed_response is not None and _is_health_response(prefixed_response):
        logger.warning(
            "SANDBOX_API_SERVER_URL=%s is missing its API path prefix: "
            "%s/health does not serve the API health payload (HTTP %s) while "
            "%s/health does. Using %r; set SANDBOX_API_SERVER_URL to that "
            "value to silence this warning.",
            api_server_url,
            base,
            response.status_code,
            prefixed,
            prefixed,
        )
        return prefixed
    logger.warning(
        "SANDBOX_API_SERVER_URL=%s: %s/health did not serve the API health "
        "payload (HTTP %s) and %s/health did not either; sandbox API calls "
        "will likely fail. Verify the URL is the full base URL including any "
        "path prefix.",
        api_server_url,
        base,
        response.status_code,
        prefixed,
    )
    return api_server_url
