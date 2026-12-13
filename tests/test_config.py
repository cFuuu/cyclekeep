import pytest
from pydantic import ValidationError

from cyclekeep.config import Settings


def test_allowed_user_ids_parsed_from_comma_string(monkeypatch):
    monkeypatch.setenv("ALLOWED_USER_IDS", "123, 456,")
    settings = Settings(_env_file=None)
    assert settings.allowed_user_ids == frozenset({123, 456})


def test_defaults_without_env(monkeypatch):
    for key in ("TG_BOT_TOKEN", "ALLOWED_USER_IDS", "DB_URL", "TIMEZONE", "AVG_WINDOW"):
        monkeypatch.delenv(key, raising=False)
    settings = Settings(_env_file=None)
    assert settings.tg_bot_token is None
    assert settings.allowed_user_ids == frozenset()
    assert settings.timezone == "Asia/Taipei"
    assert settings.avg_window == 5


def test_invalid_timezone_rejected(monkeypatch):
    monkeypatch.setenv("TIMEZONE", "Mars/Olympus")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_token_is_not_exposed_in_repr(monkeypatch):
    monkeypatch.setenv("TG_BOT_TOKEN", "secret-value")
    settings = Settings(_env_file=None)
    assert "secret-value" not in repr(settings)
