import pytest

from app import config

KEYS = [name.upper().replace("-", "_") + "_LITELLM_KEY" for name in config.APPLICATIONS]


@pytest.fixture(autouse=True)
def environment(monkeypatch, tmp_path):
    """Use fake keys, never the real .env or shell."""
    monkeypatch.setattr(config, "ENV_FILE", tmp_path / "missing.env")
    monkeypatch.delenv("LITELLM_BASE_URL", raising=False)
    for name in KEYS:
        monkeypatch.setenv(name, f"sk-{name}")


def test_each_application_has_its_own_key_and_route():
    settings = config.load_settings()
    assert settings.base_url == "http://localhost:4000/v1"
    assert [app.route for app in settings.applications.values()] == list(config.APPLICATIONS)
    assert [app.api_key for app in settings.applications.values()] == [f"sk-{k}" for k in KEYS]


def test_keys_are_hidden_when_settings_are_printed():
    assert "sk-" not in repr(config.load_settings())


def test_gateway_address_can_be_changed(monkeypatch):
    monkeypatch.setenv("LITELLM_BASE_URL", "http://gateway:4000/v1")
    assert config.load_settings().base_url == "http://gateway:4000/v1"


@pytest.mark.parametrize("missing", KEYS)
def test_missing_key_is_named(monkeypatch, missing):
    monkeypatch.delenv(missing)
    with pytest.raises(RuntimeError, match=missing):
        config.load_settings()
