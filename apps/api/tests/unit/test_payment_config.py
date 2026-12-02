"""Payment accounts per branch: loading, resolving and validating the config.

Covers spec cashfree-payments R9 and R11 (T29, T33, T35, T36): every branch can
share one account today and move to its own account or gateway later by changing
configuration only; mistakes stop the API at startup with a clear message that
never contains a secret.
"""

from __future__ import annotations

import pytest

from app.core import payment_config
from app.core.payment_config import (
    MANUAL_ACCOUNT,
    PaymentConfigError,
    get_payment_config,
    load_payment_config,
    normalize_public_url,
    webhook_url,
)

SECRET = "super-secret-value-123"


def _main(**overrides: str) -> dict[str, str]:
    env = {
        "PAYMENT_ACCOUNT_MAIN_PROVIDER": "cashfree",
        "PAYMENT_ACCOUNT_MAIN_ENV": "sandbox",
        "PAYMENT_ACCOUNT_MAIN_APP_ID": "app-id-1",
        "PAYMENT_ACCOUNT_MAIN_SECRET_KEY": SECRET,
    }
    env.update(overrides)
    return env


# --- Defaults -----------------------------------------------------------------
def test_nothing_configured_means_every_branch_is_manual() -> None:
    config = load_payment_config({})
    assert config.default_account == MANUAL_ACCOUNT
    assert config.account_for_branch("hulimavu").is_manual
    assert config.has_gateway is False


def test_the_manual_account_always_exists() -> None:
    config = load_payment_config(_main())
    assert config.get(MANUAL_ACCOUNT).is_manual


# --- One shared account (today) -----------------------------------------------
def test_all_branches_share_the_default_account() -> None:
    config = load_payment_config(_main(PAYMENT_DEFAULT_ACCOUNT="main"))
    for slug in ("hulimavu", "ecity", "jpnagar"):
        account = config.account_for_branch(slug)
        assert account.key == "main"
        assert account.provider == "cashfree"
        assert account.env == "sandbox"
        assert account.app_id == "app-id-1"
        assert account.secret_key == SECRET
        assert account.api_version == "2023-08-01"  # the verified default


def test_api_version_can_be_overridden_per_account() -> None:
    config = load_payment_config(
        _main(PAYMENT_DEFAULT_ACCOUNT="main", PAYMENT_ACCOUNT_MAIN_API_VERSION="2025-01-01")
    )
    assert config.get("main").api_version == "2025-01-01"


# --- Moving a branch later is configuration only (T33) -------------------------
def test_a_mapped_branch_uses_its_own_account() -> None:
    env = _main(
        PAYMENT_DEFAULT_ACCOUNT="main",
        PAYMENT_ACCOUNT_SECOND_PROVIDER="cashfree",
        PAYMENT_ACCOUNT_SECOND_ENV="production",
        PAYMENT_ACCOUNT_SECOND_APP_ID="app-id-2",
        PAYMENT_ACCOUNT_SECOND_SECRET_KEY="another-secret",
        PAYMENT_BRANCH_ACCOUNTS="ecity:second",
    )
    config = load_payment_config(env)
    assert config.account_for_branch("ecity").key == "second"
    assert config.account_for_branch("ecity").app_id == "app-id-2"
    assert config.account_for_branch("hulimavu").key == "main"
    assert config.account_for_branch("jpnagar").key == "main"


def test_account_names_may_contain_underscores() -> None:
    env = {
        "PAYMENT_ACCOUNT_NORTH_BRANCH_PROVIDER": "cashfree",
        "PAYMENT_ACCOUNT_NORTH_BRANCH_ENV": "sandbox",
        "PAYMENT_ACCOUNT_NORTH_BRANCH_APP_ID": "a",
        "PAYMENT_ACCOUNT_NORTH_BRANCH_SECRET_KEY": "s",
        "PAYMENT_DEFAULT_ACCOUNT": "north_branch",
    }
    assert load_payment_config(env).default_account == "north_branch"


def test_a_branch_can_stay_on_manual_while_others_use_the_gateway() -> None:
    config = load_payment_config(
        _main(PAYMENT_DEFAULT_ACCOUNT="main", PAYMENT_BRANCH_ACCOUNTS="ecity:manual")
    )
    assert config.account_for_branch("ecity").is_manual
    assert not config.account_for_branch("hulimavu").is_manual


def test_a_manual_account_needs_no_credentials() -> None:
    config = load_payment_config(
        {"PAYMENT_ACCOUNT_OFFLINE_PROVIDER": "manual", "PAYMENT_DEFAULT_ACCOUNT": "offline"}
    )
    assert config.account_for_branch("hulimavu").is_manual


def test_changing_the_mapping_does_not_change_an_order_that_stored_its_account() -> None:
    """An order keeps the account key it was created with (T35)."""
    before = load_payment_config(_main(PAYMENT_DEFAULT_ACCOUNT="main"))
    stored_key = before.account_key_for_branch("ecity")  # saved on the order

    after = load_payment_config(
        _main(
            PAYMENT_DEFAULT_ACCOUNT="main",
            PAYMENT_ACCOUNT_SECOND_PROVIDER="cashfree",
            PAYMENT_ACCOUNT_SECOND_ENV="sandbox",
            PAYMENT_ACCOUNT_SECOND_APP_ID="b",
            PAYMENT_ACCOUNT_SECOND_SECRET_KEY="t",
            PAYMENT_BRANCH_ACCOUNTS="ecity:second",
        )
    )
    assert after.account_key_for_branch("ecity") == "second"
    # Later work (webhooks, reconcile, expiry) asks for the STORED key, not the branch.
    assert after.get(stored_key).app_id == "app-id-1"


# --- Startup validation (T29, T36) ----------------------------------------------
@pytest.mark.parametrize("missing", ["PROVIDER", "ENV", "APP_ID", "SECRET_KEY"])
def test_a_missing_required_setting_stops_startup(missing: str) -> None:
    env = _main()
    del env[f"PAYMENT_ACCOUNT_MAIN_{missing}"]
    with pytest.raises(PaymentConfigError) as error:
        load_payment_config(env)
    assert "main" in str(error.value)
    assert SECRET not in str(error.value)


def test_an_empty_secret_is_treated_as_missing() -> None:
    with pytest.raises(PaymentConfigError, match="SECRET_KEY"):
        load_payment_config(_main(PAYMENT_ACCOUNT_MAIN_SECRET_KEY="  "))


def test_an_unknown_provider_is_rejected() -> None:
    with pytest.raises(PaymentConfigError, match="PROVIDER"):
        load_payment_config(_main(PAYMENT_ACCOUNT_MAIN_PROVIDER="paypal"))


def test_an_invalid_environment_is_rejected() -> None:
    with pytest.raises(PaymentConfigError, match="sandbox or production"):
        load_payment_config(_main(PAYMENT_ACCOUNT_MAIN_ENV="staging"))


def test_a_default_account_that_does_not_exist_stops_startup() -> None:
    with pytest.raises(PaymentConfigError, match="unknown account 'nope'"):
        load_payment_config(_main(PAYMENT_DEFAULT_ACCOUNT="nope"))


def test_a_branch_mapped_to_an_unknown_account_stops_startup() -> None:
    with pytest.raises(PaymentConfigError, match="unknown account 'ghost'"):
        load_payment_config(_main(PAYMENT_BRANCH_ACCOUNTS="ecity:ghost"))


@pytest.mark.parametrize("bad", ["ecity", "ecity:", ":main", "ecity=main"])
def test_a_malformed_branch_mapping_is_rejected(bad: str) -> None:
    with pytest.raises(PaymentConfigError, match="branch:account"):
        load_payment_config(_main(PAYMENT_BRANCH_ACCOUNTS=bad))


def test_a_branch_listed_twice_is_rejected() -> None:
    with pytest.raises(PaymentConfigError, match="twice"):
        load_payment_config(_main(PAYMENT_BRANCH_ACCOUNTS="ecity:main,ecity:manual"))


def test_a_misspelt_setting_is_caught_not_ignored() -> None:
    with pytest.raises(PaymentConfigError, match="Unrecognised setting"):
        load_payment_config(_main(PAYMENT_ACCOUNT_MAIN_TOKEN="x"))


def test_the_manual_account_name_is_reserved() -> None:
    with pytest.raises(PaymentConfigError, match="reserved"):
        load_payment_config({"PAYMENT_ACCOUNT_MANUAL_PROVIDER": "manual"})


def test_no_error_ever_contains_the_secret() -> None:
    bad_envs = [
        _main(PAYMENT_ACCOUNT_MAIN_ENV="staging"),
        _main(PAYMENT_ACCOUNT_MAIN_PROVIDER="paypal"),
        _main(PAYMENT_DEFAULT_ACCOUNT="nope"),
        _main(PAYMENT_BRANCH_ACCOUNTS="ecity:ghost"),
        _main(PAYMENT_ACCOUNT_MAIN_APP_ID=""),
    ]
    for env in bad_envs:
        with pytest.raises(PaymentConfigError) as error:
            load_payment_config(env)
        assert SECRET not in str(error.value)


def test_the_secret_is_not_in_the_account_repr() -> None:
    account = load_payment_config(_main()).get("main")
    assert SECRET not in repr(account)


def test_unrelated_environment_variables_are_ignored() -> None:
    config = load_payment_config({**_main(), "DATABASE_URL": "x", "PAYMENT_OTHER": "y"})
    assert set(config.accounts) == {"manual", "main"}


# --- Branch slug check (warning only) -------------------------------------------
def test_unknown_branch_slugs_are_reported() -> None:
    config = load_payment_config(_main(PAYMENT_BRANCH_ACCOUNTS="ecity:main,typo:main"))
    assert config.unknown_branch_slugs(["hulimavu", "ecity", "jpnagar"]) == ["typo"]


# --- Public URLs ------------------------------------------------------------------
@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("https://api.example.com", "https://api.example.com"),
        ("https://api.example.com/", "https://api.example.com"),
        ("  https://api.example.com  ", "https://api.example.com"),
        (
            "https://effective-tribble-g4jw5v7rpj4vfvxjr-8099.app.github.dev",
            "https://effective-tribble-g4jw5v7rpj4vfvxjr-8099.app.github.dev",
        ),
    ],
)
def test_a_good_public_url_is_accepted_and_cleaned(value: str, expected: str) -> None:
    assert normalize_public_url(value, "PUBLIC_API_URL") == expected


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "https://https://api.example.com",  # the typo that Cashfree rejected
        "https://api.example.com//webhook",  # doubled slash
        "http://api.example.com",  # not https
        "api.example.com",  # no scheme
        "https://localhost",  # not a public host
        "https://api.example.com?x=1",
        "https://api example.com",
    ],
)
def test_a_malformed_public_url_is_rejected(bad: str) -> None:
    with pytest.raises(PaymentConfigError, match="PUBLIC_API_URL"):
        normalize_public_url(bad, "PUBLIC_API_URL")


def test_the_webhook_address_carries_the_provider_and_account() -> None:
    assert (
        webhook_url("https://api.example.com/", "cashfree", "main")
        == "https://api.example.com/api/v1/webhooks/cashfree/main"
    )


# --- Loaded at startup, cached ------------------------------------------------------
@pytest.fixture
def fresh_config():
    get_payment_config.cache_clear()
    yield
    get_payment_config.cache_clear()


def _use_environment(monkeypatch: pytest.MonkeyPatch, env: dict[str, str]) -> None:
    """Pretend these are the environment variables, ignoring any real .env."""
    monkeypatch.setattr(payment_config, "_environment", lambda: dict(env))


def test_startup_fails_when_a_gateway_account_has_no_public_urls(
    monkeypatch: pytest.MonkeyPatch, fresh_config: None
) -> None:
    from app.core.config import settings

    _use_environment(monkeypatch, {**_main(), "PAYMENT_DEFAULT_ACCOUNT": "main"})
    monkeypatch.setattr(settings, "PUBLIC_API_URL", "")
    monkeypatch.setattr(settings, "PUBLIC_SITE_URL", "https://site.example.com")

    with pytest.raises(PaymentConfigError, match="PUBLIC_API_URL"):
        get_payment_config()


def test_startup_succeeds_with_valid_gateway_settings(
    monkeypatch: pytest.MonkeyPatch, fresh_config: None
) -> None:
    from app.core.config import settings

    _use_environment(monkeypatch, {**_main(), "PAYMENT_DEFAULT_ACCOUNT": "main"})
    monkeypatch.setattr(settings, "PUBLIC_API_URL", "https://api.example.com")
    monkeypatch.setattr(settings, "PUBLIC_SITE_URL", "https://site.example.com")

    config = get_payment_config()
    assert config.default_account == "main"


def test_the_app_refuses_to_start_with_a_bad_payment_setting(
    monkeypatch: pytest.MonkeyPatch, fresh_config: None
) -> None:
    from app.main import create_app

    # A gateway account with no App ID, secret or mode.
    _use_environment(monkeypatch, {"PAYMENT_ACCOUNT_MAIN_PROVIDER": "cashfree"})
    with pytest.raises(PaymentConfigError):
        create_app()


def test_the_manual_default_needs_no_public_urls(
    monkeypatch: pytest.MonkeyPatch, fresh_config: None
) -> None:
    from app.core.config import settings

    _use_environment(monkeypatch, {})
    monkeypatch.setattr(settings, "PUBLIC_API_URL", "")
    monkeypatch.setattr(settings, "PUBLIC_SITE_URL", "")
    assert get_payment_config().default_account == MANUAL_ACCOUNT
