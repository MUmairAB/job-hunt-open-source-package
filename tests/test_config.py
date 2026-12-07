"""Verify configuration defaults, path resolution and local-only boundaries."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from jobcopilot.config import ModelSettings, Settings, load_settings


def test_defaults_do_not_create_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    settings = load_settings()
    assert settings.application.mode == "manual"
    assert not settings.voice.enabled
    assert not settings.voice.spoken_replies
    assert settings.database_path == tmp_path / "data/jobcopilot.sqlite3"
    assert not (tmp_path / "data").exists()


def test_config_parent_is_default_data_directory(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text('[email]\nexport_path = "mail.mbox"\n', encoding="utf-8", newline="\n")
    settings = load_settings(path)
    assert settings.data_dir == tmp_path
    assert settings.database_path == tmp_path / "jobcopilot.sqlite3"
    assert settings.email.export_path == tmp_path / "mail.mbox"


def test_explicit_paths_use_config_parent(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text(
        'data_dir = "private"\ndatabase_path = "custom.sqlite3"\n', encoding="utf-8", newline="\n"
    )
    settings = load_settings(path)
    assert settings.data_dir == tmp_path / "private"
    assert settings.database_path == tmp_path / "custom.sqlite3"
    assert not settings.data_dir.exists()


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://example.com",
        "http://localhost.evil",
        "http://192.168.1.1",
        "http://user:secret@localhost",
        "http://localhost?key=secret",
        "http://localhost#fragment",
        "http://localhost/api",
        "http://localhost:bad",
        "http://[::1]:bad",
        "file:///tmp/model",
        "http://localhost:0",
    ],
)
def test_reject_nonlocal_or_credential_endpoints(endpoint: str) -> None:
    with pytest.raises(ValidationError):
        ModelSettings(endpoint=endpoint)


@pytest.mark.parametrize(
    "endpoint", ["http://127.0.0.1:11434", "http://[::1]:8000", "http://localhost"]
)
def test_accept_loopback_origins(endpoint: str) -> None:
    assert ModelSettings(endpoint=endpoint).endpoint == endpoint


@pytest.mark.parametrize(
    "model", ["example:cloud", "example-cloud", "example:cloud ", "https://example.com/model", ""]
)
def test_reject_obvious_remote_models(model: str) -> None:
    with pytest.raises(ValidationError):
        ModelSettings(model=model)


def test_unknown_config_and_invalid_limits_fail() -> None:
    with pytest.raises(ValidationError):
        Settings.model_validate({"cloud_fallback": True})
    with pytest.raises(ValidationError):
        Settings.model_validate({"voice": {"max_recording_seconds": 0}})


def test_missing_explicit_config_fails(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_settings(tmp_path / "missing.toml")


def test_public_example_loads() -> None:
    settings = load_settings(Path(__file__).parents[1] / "config.example.toml")
    assert settings.application.mode == "manual"
    assert settings.models.backend == "unconfigured"


def test_settings_derive_nonoptional_database_path() -> None:
    settings = Settings(data_dir=Path("private"))
    assert settings.database_path == Path("private/jobcopilot.sqlite3")


@pytest.mark.parametrize(
    "field,value",
    [
        ("daily_cap", True),
        ("daily_cap", "5"),
        ("daily_cap", 5.0),
        ("score_threshold", True),
        ("score_threshold", "0.8"),
        ("score_threshold", float("nan")),
        ("score_threshold", float("inf")),
    ],
)
def test_application_limits_reject_coercion_before_policy_snapshot(
    field: str, value: object
) -> None:
    with pytest.raises(ValidationError):
        Settings.model_validate({"application": {field: value}})


def test_application_limit_assignment_is_validated() -> None:
    settings = Settings()
    with pytest.raises(ValidationError):
        settings.application.daily_cap = True
    assert settings.application.daily_cap == 5


@pytest.mark.parametrize("model", ["openai/whisper", "organization/cloud-research-local"])
def test_accept_local_model_namespaces(model: str) -> None:
    assert ModelSettings(model=model).model == model
