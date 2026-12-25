"""Provider selection and process isolation, with synthetic keys only."""
import json
import os

import pytest

from backend.config import Settings
from backend.pi_engine import _configure
from backend.providers import BAILIAN, DEEPSEEK


@pytest.fixture(autouse=True)
def clean_environment(tmp_path, monkeypatch):
    monkeypatch.setattr("backend.config.ROOT", tmp_path)
    for name in list(os.environ):
        if name.startswith("IA_") or name in ("DASHSCOPE_API_KEY", "DEEPSEEK_API_KEY"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("IA_MODE", "pi")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "test-bailian")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-deepseek")


@pytest.mark.parametrize(("name", "spec", "other"), [
    ("bailian", BAILIAN, DEEPSEEK),
    ("deepseek", DEEPSEEK, BAILIAN),
])
def test_one_pi_provider_only(name, spec, other, tmp_path, monkeypatch):
    monkeypatch.setenv("IA_PROVIDER", name)
    monkeypatch.setenv("IA_MODEL", "")
    monkeypatch.setenv("IA_ACCESS_TOKEN", "local-login")
    settings = Settings.read()
    assert settings.mode == "pi" and settings.model == spec.model
    assert settings.gateway.base_url == spec.base_url
    env = _configure(tmp_path, settings.model, settings.gateway)
    assert env[spec.key_name] == f"test-{name}"
    assert other.key_name not in env and "IA_ACCESS_TOKEN" not in env
    config = (tmp_path / "agent" / "models.json").read_text()
    assert "test-" not in config + repr(settings) + repr(settings.gateway)
    provider = json.loads(config)["providers"]["gateway"]
    assert provider["apiKey"] == "$" + spec.key_name
    assert provider["baseUrl"] == spec.base_url
    assert provider["models"][0]["id"] == spec.model
    monkeypatch.delenv(spec.key_name)
    with pytest.raises(ValueError, match=spec.key_name):
        Settings.read()


def test_worker_requires_key_but_standalone_api_does_not(monkeypatch):
    monkeypatch.setenv("IA_EMBED_WORKER", "0")
    monkeypatch.setenv("IA_PROVIDER", "deepseek")
    assert Settings.read().gateway.key == ""
    monkeypatch.delenv("DEEPSEEK_API_KEY")
    assert Settings.read().model == DEEPSEEK.model
    with pytest.raises(ValueError, match="DEEPSEEK_API_KEY"):
        Settings.read(worker=True)


def test_default_is_keyless_demo_and_existing_pi_defaults_to_bailian(monkeypatch):
    assert Settings.read().gateway.key_name == "DASHSCOPE_API_KEY"
    monkeypatch.delenv("IA_MODE")
    monkeypatch.delenv("DASHSCOPE_API_KEY")
    monkeypatch.delenv("DEEPSEEK_API_KEY")
    settings = Settings.read()
    assert settings.mode == "demo" and settings.gateway is None


def test_migration_and_explicit_provider(monkeypatch):
    monkeypatch.setenv("IA_MODE", "bailian")
    with pytest.raises(ValueError, match="IA_MODE=pi.*IA_PROVIDER=bailian"):
        Settings.read()
    monkeypatch.setenv("IA_MODE", "pi")
    monkeypatch.setenv("IA_PROVIDER", "unknown")
    with pytest.raises(ValueError, match="IA_PROVIDER"):
        Settings.read()
    monkeypatch.setenv("IA_PROVIDER", "deepseek")
    monkeypatch.setenv("IA_MODEL", BAILIAN.model)
    with pytest.raises(ValueError, match="IA_MODEL"):
        Settings.read()


@pytest.mark.parametrize(("provider", "url"), [
    ("deepseek", BAILIAN.base_url), ("bailian", DEEPSEEK.base_url),
    ("deepseek", "https://api.deepseek.com.example.org"),
    ("deepseek", "https://api.deepseek.com:8080"),
    ("bailian", "https://user:untrusted@example.org"),
    ("bailian", "https://example.org/untrusted?secret=untrusted"),
    ("bailian", "http://example.org"), ("bailian", "ftp://localhost"),
    ("deepseek", "https://api.deepseek.com/v1/chat/completions"),
])
def test_reject_invalid_or_stale_urls(provider, url, monkeypatch):
    monkeypatch.setenv("IA_PROVIDER", provider)
    monkeypatch.setenv("IA_PI_BASE_URL", url)
    with pytest.raises(ValueError, match="IA_PI_BASE_URL") as err:
        Settings.read()
    assert "untrusted" not in str(err.value)


def test_model_and_region_override(monkeypatch):
    monkeypatch.setenv("IA_MODEL", "custom-deployment")
    monkeypatch.setenv("IA_PI_BASE_URL", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1/")
    settings = Settings.read()
    assert settings.model == "custom-deployment"
    assert settings.gateway.base_url == "https://dashscope-intl.aliyuncs.com/compatible-mode/v1"
    monkeypatch.setenv("IA_MODEL", "--help")
    with pytest.raises(ValueError, match="IA_MODEL"):
        Settings.read()
