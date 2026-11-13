"""Validate extraction structure and mechanical source evidence boundaries."""

from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

NonemptyText = Annotated[str, Field(min_length=1)]
NonnegativeNumber = Annotated[float, Field(ge=0, allow_inf_nan=False)]
Seniority = Literal["junior", "intermediate", "senior", "unknown"]
RemoteType = Literal["remote", "hybrid", "onsite", "unknown"]
VisaSponsorship = Literal["yes", "no", "unknown"]
SalaryPeriod = Literal["hour", "day", "week", "month", "year", "unknown"]


class ExtractionModel(BaseModel):
    """Reject coercion and unexpected keys at the external boundary."""

    model_config = ConfigDict(
        extra="forbid", strict=True, frozen=True, revalidate_instances="always"
    )


class SourceSpan(ExtractionModel):
    """Store start-inclusive, end-exclusive Unicode code-point offsets."""

    start: Annotated[int, Field(ge=0)]
    end: Annotated[int, Field(gt=0)]
    quote: NonemptyText

    @model_validator(mode="after")
    def check_order(self) -> Self:
        """Reject empty or reversed spans before checking the source."""
        if self.end <= self.start:
            raise ValueError("Span end must follow its start")
        return self


class ExtractedValue[ValueType](ExtractionModel):
    """Pair a typed value with evidence; only unknown may omit evidence."""

    value: ValueType
    span: SourceSpan | None = None

    @model_validator(mode="after")
    def require_evidence(self) -> Self:
        """Require a source quote for each known value."""
        if self.span is None and self.value != "unknown":
            raise ValueError("Known values require a source span")
        return self


class YearsExperience(ExtractionModel):
    """Represent a stated experience bound without inventing a missing bound."""

    minimum: NonnegativeNumber | None = None
    maximum: NonnegativeNumber | None = None
    span: SourceSpan

    @model_validator(mode="after")
    def check_bounds(self) -> Self:
        """Require at least one bound and preserve range order."""
        if self.minimum is None and self.maximum is None:
            raise ValueError("At least one experience bound is required")
        if self.minimum is not None and self.maximum is not None and self.minimum > self.maximum:
            raise ValueError("Experience minimum exceeds maximum")
        return self


class Salary(ExtractionModel):
    """Represent stated pay with explicit unknown currency and period options."""

    minimum: NonnegativeNumber | None = None
    maximum: NonnegativeNumber | None = None
    currency: Annotated[str, Field(pattern=r"^(?:[A-Z]{3}|unknown)$")] = "unknown"
    period: SalaryPeriod = "unknown"
    span: SourceSpan

    @model_validator(mode="after")
    def check_bounds(self) -> Self:
        """Require at least one amount and preserve range order."""
        if self.minimum is None and self.maximum is None:
            raise ValueError("At least one salary amount is required")
        if self.minimum is not None and self.maximum is not None and self.minimum > self.maximum:
            raise ValueError("Salary minimum exceeds maximum")
        return self


class Extraction(ExtractionModel):
    """Store optional posting facts with immutable evidence collections."""

    title: ExtractedValue[NonemptyText] | None = None
    seniority: ExtractedValue[Seniority] | None = None
    locations: tuple[ExtractedValue[NonemptyText], ...] = ()
    remote_type: ExtractedValue[RemoteType] | None = None
    visa_sponsorship: ExtractedValue[VisaSponsorship] | None = None
    years_experience: YearsExperience | None = None
    must_have_skills: tuple[ExtractedValue[NonemptyText], ...] = ()
    nice_to_have_skills: tuple[ExtractedValue[NonemptyText], ...] = ()
    salary: Salary | None = None

    @field_validator("locations", "must_have_skills", "nice_to_have_skills", mode="before")
    @classmethod
    def freeze_collections(cls, value: Any) -> Any:
        """Accept external arrays while retaining immutable validated items."""
        if isinstance(value, list):
            return tuple(value)
        return value


def validate_extraction(description: str, output: Any) -> Extraction:
    """Validate output against the unchanged input description.

    Offsets count Python Unicode code points, not bytes or UTF-16 units. Quote
    equality is a mechanical provenance check, not proof that a quote supports
    the extracted meaning. Semantic quality requires a separate evaluator.
    Untrusted source text remains inert data; this function executes no content.
    """
    if not isinstance(description, str):
        raise TypeError("Description must be text")
    extraction = (
        Extraction.model_validate_json(output)
        if isinstance(output, (str, bytes, bytearray))
        else Extraction.model_validate(output)
    )
    values = [
        extraction.title,
        extraction.seniority,
        extraction.remote_type,
        extraction.visa_sponsorship,
        extraction.years_experience,
        extraction.salary,
        *extraction.locations,
        *extraction.must_have_skills,
        *extraction.nice_to_have_skills,
    ]
    for value in values:
        if value is None or value.span is None:
            continue
        span = value.span
        if span.end > len(description) or description[span.start : span.end] != span.quote:
            raise ValueError("Source span does not match the input description")
    return extraction
