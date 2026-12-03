"""Payment accounts per branch, read from the environment.

A *payment account* is one named set of gateway credentials (provider, mode, App
ID, secret key). Several branches may share an account, and a branch can later
move to a different account or gateway by changing configuration only: no code
change and no database change. Secrets live only in the environment, never in
the database or the admin screens.

Environment variables (all optional; with none set every branch stays on the
built-in ``manual`` account, which is today's manual UPI behaviour)::

    PAYMENT_DEFAULT_ACCOUNT=main                 # account for unmapped branches
    PAYMENT_ACCOUNT_MAIN_PROVIDER=cashfree       # cashfree | manual
    PAYMENT_ACCOUNT_MAIN_ENV=sandbox             # sandbox | production
    PAYMENT_ACCOUNT_MAIN_APP_ID=...
    PAYMENT_ACCOUNT_MAIN_SECRET_KEY=...
    PAYMENT_ACCOUNT_MAIN_API_VERSION=2023-08-01  # optional
    PAYMENT_BRANCH_ACCOUNTS=hulimavu:main,ecity:second   # optional

Validation runs at startup. Errors name the account and the variable, and NEVER
print a secret value.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from urllib.parse import urlsplit

from dotenv import dotenv_values

MANUAL_ACCOUNT = "manual"
SUPPORTED_PROVIDERS = ("cashfree", "manual")
GATEWAY_ENVS = ("sandbox", "production")
DEFAULT_CASHFREE_API_VERSION = "2023-08-01"

_ACCOUNT_PREFIX = "PAYMENT_ACCOUNT_"
_FIELDS = ("PROVIDER", "ENV", "APP_ID", "SECRET_KEY", "API_VERSION")


class PaymentConfigError(ValueError):
    """The payment configuration is invalid. Never contains a secret value."""


@dataclass(frozen=True)
class PaymentAccount:
    """One payment account. ``secret_key`` is excluded from ``repr``."""

    key: str
    provider: str
    env: str = ""
    app_id: str = ""
    secret_key: str = field(default="", repr=False)
    api_version: str = ""

    @property
    def is_manual(self) -> bool:
        return self.provider == "manual"


@dataclass(frozen=True)
class PaymentConfig:
    accounts: Mapping[str, PaymentAccount]
    default_account: str
    branch_accounts: Mapping[str, str]

    def get(self, key: str) -> PaymentAccount:
        """The account with this key, or a clear error if it was removed."""
        try:
            return self.accounts[key]
        except KeyError:
            raise PaymentConfigError(f"Unknown payment account '{key}'.") from None

    def account_key_for_branch(self, branch_slug: str) -> str:
        """The mapped account for a branch, else the default."""
        return self.branch_accounts.get(branch_slug, self.default_account)

    def account_for_branch(self, branch_slug: str) -> PaymentAccount:
        return self.get(self.account_key_for_branch(branch_slug))

    @property
    def has_gateway(self) -> bool:
        return any(not a.is_manual for a in self.accounts.values())

    def unknown_branch_slugs(self, known_slugs: Iterable[str]) -> list[str]:
        """Mapped slugs that match no branch (a likely typo); for a warning."""
        known = set(known_slugs)
        return sorted(s for s in self.branch_accounts if s not in known)


def _split_account_variable(name: str) -> tuple[str, str] | None:
    """``PAYMENT_ACCOUNT_SECOND_ACCT_APP_ID`` -> ``("second_acct", "APP_ID")``."""
    if not name.startswith(_ACCOUNT_PREFIX):
        return None
    rest = name[len(_ACCOUNT_PREFIX) :]
    for field_name in sorted(_FIELDS, key=len, reverse=True):
        suffix = f"_{field_name}"
        if rest.endswith(suffix) and len(rest) > len(suffix):
            return rest[: -len(suffix)].lower(), field_name
    raise PaymentConfigError(
        f"Unrecognised setting {name}. Each account setting must end in one of: "
        + ", ".join(_FIELDS)
        + "."
    )


def _build_account(key: str, values: Mapping[str, str]) -> PaymentAccount:
    if key == MANUAL_ACCOUNT:
        raise PaymentConfigError(
            "The account name 'manual' is reserved for the built-in manual account."
        )
    provider = values.get("PROVIDER", "").strip().lower()
    if provider not in SUPPORTED_PROVIDERS:
        raise PaymentConfigError(
            f"Payment account '{key}': PROVIDER must be one of "
            f"{', '.join(SUPPORTED_PROVIDERS)} (PAYMENT_ACCOUNT_{key.upper()}_PROVIDER)."
        )
    if provider == "manual":
        return PaymentAccount(key=key, provider="manual")

    env = values.get("ENV", "").strip().lower()
    if env not in GATEWAY_ENVS:
        raise PaymentConfigError(
            f"Payment account '{key}': ENV must be sandbox or production "
            f"(PAYMENT_ACCOUNT_{key.upper()}_ENV)."
        )
    for required in ("APP_ID", "SECRET_KEY"):
        if not values.get(required, "").strip():
            raise PaymentConfigError(
                f"Payment account '{key}': {required} is missing "
                f"(PAYMENT_ACCOUNT_{key.upper()}_{required})."
            )
    return PaymentAccount(
        key=key,
        provider=provider,
        env=env,
        app_id=values["APP_ID"].strip(),
        secret_key=values["SECRET_KEY"].strip(),
        api_version=values.get("API_VERSION", "").strip() or DEFAULT_CASHFREE_API_VERSION,
    )


def _parse_branch_accounts(raw: str, accounts: Mapping[str, PaymentAccount]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for entry in (e.strip() for e in raw.split(",")):
        if not entry:
            continue
        slug, sep, account = (part.strip() for part in entry.partition(":"))
        if not sep or not slug or not account:
            raise PaymentConfigError(
                f"PAYMENT_BRANCH_ACCOUNTS entry '{entry}' must look like branch:account."
            )
        account = account.lower()
        if account not in accounts:
            raise PaymentConfigError(
                f"PAYMENT_BRANCH_ACCOUNTS maps '{slug}' to unknown account '{account}'."
            )
        if slug in mapping:
            raise PaymentConfigError(f"PAYMENT_BRANCH_ACCOUNTS lists '{slug}' twice.")
        mapping[slug] = account
    return mapping


def load_payment_config(environ: Mapping[str, str]) -> PaymentConfig:
    """Build and validate the payment configuration from environment variables."""
    grouped: dict[str, dict[str, str]] = {}
    for name, value in environ.items():
        parts = _split_account_variable(name)
        if parts is None:
            continue
        key, field_name = parts
        grouped.setdefault(key, {})[field_name] = value or ""

    accounts: dict[str, PaymentAccount] = {MANUAL_ACCOUNT: PaymentAccount(MANUAL_ACCOUNT, "manual")}
    for key in sorted(grouped):
        accounts[key] = _build_account(key, grouped[key])

    default = (environ.get("PAYMENT_DEFAULT_ACCOUNT") or MANUAL_ACCOUNT).strip().lower()
    if default not in accounts:
        raise PaymentConfigError(
            f"PAYMENT_DEFAULT_ACCOUNT names unknown account '{default}'."
        )
    raw_mapping = environ.get("PAYMENT_BRANCH_ACCOUNTS") or ""
    branch_accounts = _parse_branch_accounts(raw_mapping, accounts)
    return PaymentConfig(
        accounts=accounts, default_account=default, branch_accounts=branch_accounts
    )


def normalize_public_url(value: str, setting_name: str) -> str:
    """A clean public HTTPS base URL (no trailing slash), or a clear error.

    Cashfree rejects a malformed ``notify_url`` with HTTP 400, so a typo such as
    ``https://https://host`` or ``host//path`` must be caught at startup.
    """
    text = (value or "").strip()
    if not text:
        raise PaymentConfigError(f"{setting_name} must be set when a payment gateway is used.")
    parts = urlsplit(text)
    problems = (
        parts.scheme != "https"
        or not parts.hostname
        or "." not in parts.hostname
        or parts.query
        or parts.fragment
        or "//" in parts.path
        or " " in text
    )
    if problems or text.lower().count("https://") + text.lower().count("http://") != 1:
        raise PaymentConfigError(
            f"{setting_name} must be a public https:// address with one scheme and "
            "no doubled slashes, for example https://api.example.com."
        )
    return text.rstrip("/")


def webhook_url(api_base_url: str, provider: str, account_key: str) -> str:
    """The address Cashfree posts to for an order of this account."""
    return f"{api_base_url.rstrip('/')}/api/v1/webhooks/{provider}/{account_key}"


def _environment() -> dict[str, str]:
    """``.env`` values overlaid by real environment variables (the latter win)."""
    merged: dict[str, str] = {k: v for k, v in dotenv_values(".env").items() if v is not None}
    merged.update(os.environ)
    return merged


@lru_cache
def get_payment_config() -> PaymentConfig:
    """Load, validate and cache the payment configuration (raises at startup)."""
    # Imported here so this module has no import-time dependency on Settings.
    from app.core.config import settings

    config = load_payment_config(_environment())
    if config.has_gateway:
        normalize_public_url(settings.PUBLIC_API_URL, "PUBLIC_API_URL")
        normalize_public_url(settings.PUBLIC_SITE_URL, "PUBLIC_SITE_URL")
    return config
