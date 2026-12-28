"""The lab generator must not leak admin or test settings into the web process."""
from pathlib import Path

from dotenv import dotenv_values
import pytest
from sqlalchemy.engine import make_url

from deploy.trial.prepare import prepare
from evaluation.profile import generate

ROOT = Path(__file__).resolve().parents[1]


def trial(path):
    (path / ".env.project.example").write_bytes((ROOT / ".env.project.example").read_bytes())
    return path / ".env", path / "data/trial/compose.env"


def test_generated_profiles_separate_root_app_and_test(tmp_path):
    settings, secrets = trial(tmp_path)
    prepare(tmp_path)
    a, s = dotenv_values(settings), dotenv_values(secrets)
    assert set(s) == {"TRIAL_DB", "TRIAL_ROOT", "TRIAL_REDIS"}
    assert not set(s).intersection(a)
    assert s["TRIAL_ROOT"] not in settings.read_text()
    assert "IA_TEST_DATABASE_URL" not in a
    assert a["IA_PROVIDER"] == "private" and a["IA_PLATFORM"] == "1"
    assert a["IA_NETWORK"] == "isolated"
    assert a["IA_WORKSPACE"] == "ia-trial" and a["IA_DATA_DIR"] == "./data/trial/documents"
    url = make_url(a["IA_DATABASE_URL"])
    assert (url.host, url.port, url.database) == ("127.0.0.1", 13416, "ia_platform")
    assert url.password == s["TRIAL_DB"]
    assert make_url(a["IA_REDIS_URL"]).password == s["TRIAL_REDIS"]
    assert a["IA_KAFKA_BOOTSTRAP"] == "127.0.0.1:29194"
    assert all(f.stat().st_mode & 0o077 == 0 for f in (settings, secrets))
    with pytest.raises(FileExistsError):
        prepare(tmp_path)
    assert a == dotenv_values(settings) and s == dotenv_values(secrets)
    settings.unlink()
    with pytest.raises(FileExistsError):
        prepare(tmp_path)
    assert not settings.exists() and s == dotenv_values(secrets)


def test_existing_configuration_is_untouched(tmp_path):
    settings, secrets = trial(tmp_path)
    settings.write_text("existing")
    with pytest.raises(FileExistsError):
        prepare(tmp_path)
    assert settings.read_text() == "existing" and not secrets.exists()


def test_failure_injection_profile_still_uses_separate_database(tmp_path):
    out = tmp_path / ".env.trial"
    generate(out)
    env = dotenv_values(out)
    assert make_url(env["IA_TEST_DATABASE_URL"]).database == "ia_platform_test"
    assert make_url(env["IA_DATABASE_URL"]).database == "ia_platform"
    with pytest.raises(FileExistsError):
        generate(out)
    assert env == dotenv_values(out)
