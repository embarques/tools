"""Tenant-scoped EMSYS JSON API transport for catalog imports."""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path

from dotenv import dotenv_values, find_dotenv
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


def configured_api_token(settings):
    """Share the configured Firebase token between tools HTTP and Rust operations."""
    token = os.environ.get("EMSYS_API_TOKEN", "").strip() or settings.api.access_token.get_secret_value().strip()
    if not token:
        explicit = settings.transfer.cli_env_file.strip()
        path = Path(explicit).expanduser() if explicit else find_dotenv(usecwd=True)
        if explicit and not path.is_file():
            raise ValueError("The configured transfer.cli_env_file does not exist")
        if path:
            token = (dotenv_values(path).get("EMSYS_API_TOKEN") or "").strip()
    if not token:
        raise ValueError("Set api.access_token in private db.toml or EMSYS_API_TOKEN in the environment/.env to a valid Firebase token; no auth login is required")
    if not token.isascii() or any(char.isspace() or not char.isprintable() for char in token):
        raise ValueError("Invalid api.access_token or EMSYS_API_TOKEN configuration")
    return token


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


@dataclass(frozen=True)
class TenantAPI:
    resource = ""

    url: str
    company_id: str
    token: str = field(repr=False)

    @classmethod
    def from_settings(cls, settings, company_id):
        url = settings.api.base_url.rstrip("/")
        parts = urlsplit(url)
        local_http = parts.scheme == "http" and parts.hostname in {"localhost", "127.0.0.1", "::1"}
        if (not parts.hostname or (parts.scheme != "https" and not local_http)
                or parts.username or parts.password or parts.query or parts.fragment):
            raise ValueError("Set api.base_url to the trusted HTTPS EMSYS API URL including /v1")
        if not parts.path.endswith("/v1"):
            raise ValueError("api.base_url must end in /v1")
        token = configured_api_token(settings)
        return cls(url, company_id, token)

    def request(self, method, item_id=None, payload=None):
        endpoint = f"{self.url}/{self.resource}"
        if item_id is not None:
            endpoint += f"/{item_id}"
        request = Request(
            endpoint,
            data=json.dumps(payload, allow_nan=False).encode() if payload is not None else None,
            method=method,
            headers={"Authorization": f"Bearer {self.token}", "X-Company-ID": self.company_id,
                     "Accept": "application/json", "Content-Type": "application/json"},
        )
        try:
            with build_opener(_NoRedirect()).open(request, timeout=30) as response:
                return response.status, json.load(response)
        except HTTPError as exc:
            # Do not record error bodies or headers that might contain credentials.
            status = exc.code
            exc.close()
            return status, None
        except (URLError, TimeoutError, OSError, ValueError):
            raise ValueError(f"EMSYS {method} request failed or returned invalid JSON") from None
