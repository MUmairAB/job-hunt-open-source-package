"""Validate local configuration without initializing services or storage."""

import ipaddress
import tomllib
from pathlib import Path
from typing import Literal, Self
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from jobcopilot.runtime import Device


class Configuration(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_default=True)


SeniorityLevel = Literal["intern", "junior", "intermediate", "senior", "lead"]


def _default_seniority() -> list[SeniorityLevel]:
    return ["junior", "intermediate"]


class TargetSettings(Configuration):
    """Describe the jobs the user wants; matching applies these as hard filters.

    `markets` and `visa_needs` are descriptive notes. Work countries are where
    the user needs no sponsorship. Onsite and hybrid roles must be in a commute
    city unless relocation is accepted; remote roles must be open to a work
    country.
    """

    markets: list[str] = Field(default_factory=lambda: ["Canada", "Remote open to Canada"])
    roles: list[str] = Field(
        default_factory=lambda: ["AI Engineer", "ML Engineer", "Applied Scientist"]
    )
    seniority: list[SeniorityLevel] = Field(default_factory=_default_seniority)
    visa_needs: str | None = None
    work_countries: list[str] = Field(default_factory=lambda: ["Canada"])
    commute_cities: list[str] = Field(default_factory=list)
    remote: bool = True
    relocate: bool = False
    max_years_required: int | None = Field(default=None, ge=0, le=50)


class MatchSettings(Configuration):
    """Weight the ranking components; each component lies between 0 and 1."""

    coverage_weight: float = Field(default=1.0, ge=0, le=10)
    profile_weight: float = Field(default=1.0, ge=0, le=10)
    role_weight: float = Field(default=1.0, ge=0, le=10)
    nice_to_have_weight: float = Field(default=0.5, ge=0, le=1)
    related_skill_credit: float = Field(default=0.5, ge=0, le=1)
    extractor_version: str | None = None


class EmailSettings(Configuration):
    method: Literal["unconfigured", "mbox"] = "mbox"
    export_path: Path | None = None


class ModelSettings(Configuration):
    backend: Literal["unconfigured", "ollama", "pytorch", "mlx", "native"] = "unconfigured"
    model: str | None = None
    embedding_model: str | None = None
    reranker_model: str | None = None
    endpoint: str = "http://127.0.0.1:11434"
    device: Device = Device.AUTO
    allow_cpu_fallback: bool = False

    @field_validator("endpoint")
    @classmethod
    def validate_endpoint(cls, value: str) -> str:
        """Accept only literal loopback hosts or localhost without credentials."""
        parsed = urlsplit(value)
        try:
            port = parsed.port
            host = parsed.hostname
            if host == "localhost":
                local = True
            else:
                local = host is not None and ipaddress.ip_address(host).is_loopback
        except ValueError:
            raise ValueError("Invalid loopback endpoint") from None
        if (
            not local
            or parsed.scheme not in {"http", "https"}
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or parsed.path not in {"", "/"}
            or port == 0
        ):
            raise ValueError("Model endpoint must be a credential-free loopback origin")
        return value

    @field_validator("model", "embedding_model", "reranker_model")
    @classmethod
    def validate_model(cls, value: str | None) -> str | None:
        """Reject URLs and explicit :cloud/-cloud selectors, not local namespaces.

        Identifier validation cannot prove daemon locality; a future adapter must
        disable cloud execution and validate the installed model before use.
        """
        if value is not None and (
            not value.strip()
            or value != value.strip()
            or value.lower().endswith((":cloud", "-cloud"))
            or "://" in value
        ):
            raise ValueError("Choose an installed local model identifier")
        return value


class SourceSettings(Configuration):
    close_after_missed_fetches: int = Field(default=3, ge=1, le=100)


class TrackerSettings(Configuration):
    follow_up_days: int = Field(default=14, ge=1, le=365)


class VoiceSettings(Configuration):
    enabled: bool = False
    language: Literal["en"] = "en"
    transcription_model_path: Path | None = None
    transcription_executable: Path | None = None
    synthesis_executable: Path | None = None
    device: Device = Device.AUTO
    allow_cpu_fallback: bool = False
    output_voice: str | None = None
    spoken_replies: bool = False
    max_recording_seconds: int = Field(default=60, ge=1, le=60)
    processing_timeout_seconds: int = Field(default=120, ge=1, le=600)
    retain_audio: Literal[False] = False


class ApplicationSettings(Configuration):
    model_config = ConfigDict(strict=True, validate_assignment=True)

    mode: Literal["manual", "assisted", "auto"] = "manual"
    daily_cap: int = Field(default=5, ge=1)
    score_threshold: float = Field(default=0.8, ge=0, le=1)
    allowed_domains: list[str] = Field(default_factory=list)


class Settings(Configuration):
    data_dir: Path = Path("data")
    database_path: Path = Path("data/jobcopilot.sqlite3")
    target: TargetSettings = Field(default_factory=TargetSettings)
    match: MatchSettings = Field(default_factory=MatchSettings)
    email: EmailSettings = Field(default_factory=EmailSettings)
    models: ModelSettings = Field(default_factory=ModelSettings)
    sources: SourceSettings = Field(default_factory=SourceSettings)
    tracker: TrackerSettings = Field(default_factory=TrackerSettings)
    voice: VoiceSettings = Field(default_factory=VoiceSettings)
    application: ApplicationSettings = Field(default_factory=ApplicationSettings)

    @model_validator(mode="after")
    def derive_database_path(self) -> Self:
        """Derive the database location unless explicitly configured."""
        if "database_path" not in self.model_fields_set:
            self.database_path = self.data_dir / "jobcopilot.sqlite3"
        return self


def load_settings(path: Path | None = None) -> Settings:
    """Read TOML; resolve paths without creating directories or opening a database.

    With no file, paths are based on the working directory. For an existing
    config, omitted data_dir means the config's directory. An explicit data_dir
    and other relative paths are relative to the config's directory; the omitted
    database_path is data_dir/jobcopilot.sqlite3. No environment overrides apply.
    """
    config_path = path if path is not None else Path("data/config.toml")
    if path is None and not config_path.exists():
        settings = Settings()
        base = Path.cwd()
    else:
        with config_path.open("rb") as stream:
            values = tomllib.load(stream)
        values.setdefault("data_dir", ".")
        settings = Settings.model_validate(values)
        base = config_path.resolve().parent

    def resolve(value: Path) -> Path:
        """Resolve a path against the selected configuration base."""
        return (base / value).resolve()

    settings.data_dir = resolve(settings.data_dir)
    settings.database_path = resolve(settings.database_path)
    if settings.email.export_path is not None:
        settings.email.export_path = resolve(settings.email.export_path)
    if settings.voice.transcription_model_path is not None:
        settings.voice.transcription_model_path = resolve(settings.voice.transcription_model_path)
    if settings.voice.transcription_executable is not None:
        settings.voice.transcription_executable = resolve(settings.voice.transcription_executable)
    if settings.voice.synthesis_executable is not None:
        settings.voice.synthesis_executable = resolve(settings.voice.synthesis_executable)
    return settings
