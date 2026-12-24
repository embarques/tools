from __future__ import annotations

from pathlib import Path
from typing import Optional

import click
import tomllib
from pydantic import BaseModel, Field, PrivateAttr, SecretStr

from pg2mongo.mongo_uri import build_mongo_uri

DEFAULT_CONFIG_NAME = "db.toml"


def _find_db_toml() -> Path | None:
    for candidate in (Path.cwd() / DEFAULT_CONFIG_NAME, Path.home() / DEFAULT_CONFIG_NAME):
        if candidate.is_file():
            return candidate
    return None


def resolve_config_path(config_path: Optional[str]) -> Path:
    """Resolve cwd, home, then an explicit fallback without silently changing targets."""
    found = _find_db_toml()
    explicit = Path(config_path).expanduser() if config_path else None

    if found is not None:
        if explicit is not None and explicit.resolve() != found.resolve():
            raise click.ClickException(
                f"Config conflict: {found} takes precedence over {explicit}. "
                "Remove the higher-priority db.toml or run from the intended directory "
                "before passing a different --config."
            )
        return found

    if explicit is not None:
        if not explicit.is_file():
            raise click.ClickException(f"Config file not found: {explicit}")
        return explicit

    raise click.ClickException(
        "No configuration found.\n"
        f"  Searched: {Path.cwd() / DEFAULT_CONFIG_NAME}, {Path.home() / DEFAULT_CONFIG_NAME}\n"
        f"  Pass an explicit fallback: pg2mongo -c /path/to/{DEFAULT_CONFIG_NAME}"
    )


class PostgresConfig(BaseModel):
    server: str
    port: int = 5432
    db: str
    username: str
    password: str
    schema_name: str = "public"


class MongoConfig(BaseModel):
    uri: str
    db: str
    username: str = ""
    password: str = ""
    company_id: str = ""
    registry_db: str = "clientdb"

    def build_uri(self) -> str:
        """Return connection URI, injecting creds only when absent from *uri*."""
        return build_mongo_uri(self.uri, self.username, self.password)


class APIConfig(BaseModel):
    project_dir: str = ""  # Optional API checkout used only to build the bundled local engine.
    base_url: str = ""
    access_token: SecretStr = SecretStr("")


class AdminConfig(BaseModel):
    name: str = ""
    uid: str = ""
    email: str = ""
    branch_id: int | None = Field(default=None, ge=1, le=65535, strict=True)
    service_account: str = ""  # Local authorized Firebase Admin SDK JSON path for direct migration.


class LegacyConfig(BaseModel):
    base_url: str = ""
    authorization: SecretStr = SecretStr("")
    cookie: SecretStr = SecretStr("")
    page_size: int = Field(default=100, ge=1, le=1000)


class TransferConfig(BaseModel):
    upsert_key: str = "oldID"
    snapshot_dir: str = "~/.pg2mongo/snapshots"
    user_activity_extract: str = ""
    predefined_route_extract: str = ""
    pickup_extract: str = ""
    pickup_actor_uid: str = ""
    container_extract: str = ""
    customer_extract: str = ""
    employee_extract: str = ""
    employee_actor_uid: str = ""
    employee_cli: str = "emsys-cli"
    cli_env_file: str = ""
    employee_reconciled_existing: bool = False
    invoice_description_extract: str = ""
    invoice_description_exclusions: dict[int, str] = Field(default_factory=dict)


class Settings(BaseModel):
    _config_path: Path | None = PrivateAttr(default=None)
    postgres: PostgresConfig
    mongo: MongoConfig
    transfer: TransferConfig = Field(default_factory=TransferConfig)
    admin: AdminConfig = Field(default_factory=AdminConfig)
    api: APIConfig = Field(default_factory=APIConfig)
    legacy: LegacyConfig = Field(default_factory=LegacyConfig)

    @property
    def employee_actor_uid(self) -> str:
        """Explicit legacy audit actor overrides the configured administrator default."""
        return self.transfer.employee_actor_uid.strip() or self.admin.uid.strip()


def load_settings(config_path: Optional[str]) -> Settings:
    """
    Load settings from ``db.toml``.

    Searches the current directory, then the user home directory, then the
    explicit ``-c`` fallback. Conflicting explicit paths are rejected.
    """
    path = resolve_config_path(config_path)

    with open(path, "rb") as f:
        data = tomllib.load(f)

    pg_data = data.get("postgres", {})
    mongo_data = data.get("mongo", {})
    transfer_data = data.get("transfer", {})

    pg = PostgresConfig(**pg_data)
    mongo = MongoConfig(**mongo_data)
    transfer = TransferConfig(**transfer_data)

    settings = Settings(postgres=pg, mongo=mongo, transfer=transfer, admin=AdminConfig(**data.get("admin", {})), api=APIConfig(**data.get("api", {})), legacy=LegacyConfig(**data.get("legacy", {})))
    settings._config_path = path.resolve()
    return settings
