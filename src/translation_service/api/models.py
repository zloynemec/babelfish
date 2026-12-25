import re
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)
from pydantic.json_schema import SkipJsonSchema

from translation_service.core.errors import TextTooLargeError
from translation_service.services.content import parse_page_url

LanguageCode = Annotated[
    str,
    StringConstraints(pattern=r"^[a-z]{2,3}(-[A-Za-z0-9]+)*$"),
]
ProviderName = Annotated[str, StringConstraints(min_length=1, pattern=re.compile(r"\S"))]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TranslateRequest(StrictModel):
    text: str = Field(min_length=1)
    target_language: LanguageCode
    source_language: LanguageCode = Field(default=None)  # type: ignore[assignment]
    translator: ProviderName = Field(default=None)  # type: ignore[assignment]
    translator_params: dict[str, Any] = Field(
        default_factory=dict,
        json_schema_extra={"default": {}},
    )


class OperationMetadata(StrictModel):
    duration_ms: int = Field(ge=0)
    model: str | None = Field(
        description="Model that produced the result. Null if no single model can be identified."
    )
    fallback_used: bool = Field(
        description="True if a backup model produced the result or processed any content batch."
    )


class TranslationMetadata(OperationMetadata):
    model_config = ConfigDict(extra="allow")


class TranslateResponse(StrictModel):
    translation: str
    source_language: LanguageCode
    target_language: LanguageCode
    translator: str
    metadata: TranslationMetadata


class LanguagePair(StrictModel):
    source: LanguageCode
    target: LanguageCode


class TranslatorDescriptor(StrictModel):
    name: str
    ready: bool
    supported_language_pairs: list[LanguagePair] | None


class TranslatorListResponse(StrictModel):
    translators: list[TranslatorDescriptor]
    default_translator: str


class TranslatorHealth(StrictModel):
    name: str
    ready: bool


class ErrorBody(StrictModel):
    code: str
    message: str
    details: dict[str, Any]
    request_id: str


class ErrorEnvelope(StrictModel):
    error: ErrorBody


class PageSourceRequest(StrictModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "description": "Exactly one of url, html, or text must be provided.",
            "oneOf": [
                {"required": ["url"]},
                {"required": ["html"]},
                {"required": ["text"]},
            ],
        },
    )

    url: str | SkipJsonSchema[None] = Field(
        default=None,
        description=(
            "Absolute URL. Malformed values return 400 invalid_request. "
            "The fetch policy allows only public HTTP(S) URLs without credentials. "
            "One fetch deadline covers DNS, connection, redirects, and response reading. "
            "An expired fetch deadline returns 502 content_fetch_failed."
        ),
    )
    html: str | SkipJsonSchema[None] = None
    text: str | SkipJsonSchema[None] = None

    @field_validator("url")
    @classmethod
    def validate_url(cls, url: str | None) -> str | None:
        if url is not None:
            try:
                parse_page_url(url)
            except ValueError:
                raise ValueError("url must be a valid absolute URL") from None
        return url

    @model_validator(mode="after")
    def exactly_one_input(self) -> "PageSourceRequest":
        values = (self.url, self.html, self.text)
        if sum(field in self.model_fields_set for field in ("url", "html", "text")) != 1:
            raise ValueError("exactly one of url, html, text is required")
        if not any(value is not None and value.strip() for value in values):
            raise ValueError("input must not be blank")
        return self


_MODEL_DESCRIPTION = (
    "Set `model` to use only that model. If omitted, Iishko tries the next configured "
    "model when the current one is unavailable."
)


class AnnotateRequest(PageSourceRequest):
    annotator: ProviderName | None = None
    annotator_params: dict[str, Any] = Field(
        default_factory=dict, json_schema_extra={"default": {}}, description=_MODEL_DESCRIPTION
    )


class ContentRequest(PageSourceRequest):
    annotator: ProviderName | None = None
    annotator_params: dict[str, Any] = Field(
        default_factory=dict, json_schema_extra={"default": {}}, description=_MODEL_DESCRIPTION
    )


class AnnotationMetadata(OperationMetadata):
    truncated: bool


class AnnotateResponse(StrictModel):
    annotation: str = Field(
        description="Two or three sentences. Abbreviations such as Dr. stay within a sentence."
    )
    annotator: str
    metadata: AnnotationMetadata


class ContentMetadata(OperationMetadata):
    models: list[str] = Field(description="Distinct models in order of first use across batches.")
    truncated: Literal[False]


class ContentResponse(StrictModel):
    content: str = Field(min_length=1, description="Cleaned source text in page order.")
    annotator: str
    metadata: ContentMetadata


class AnnotatorDescriptor(StrictModel):
    name: str
    ready: bool


class AnnotatorListResponse(StrictModel):
    annotators: list[AnnotatorDescriptor]
    default_annotator: str


class HealthChecks(StrictModel):
    live: Literal[True]
    translator: TranslatorHealth
    iishko: bool
    translators: list[TranslatorHealth]
    annotators: list[AnnotatorDescriptor]


class HealthResponse(StrictModel):
    status: Literal["ok", "degraded", "not_ready"]
    checks: HealthChecks


ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    status_code: {"model": ErrorEnvelope} for status_code in (400, 404, 413, 422, 500, 503, 504)
}

ANNOTATION_ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    status_code: {"model": ErrorEnvelope}
    for status_code in (400, 403, 404, 413, 415, 422, 502, 503, 504)
}


class TitleRequest(StrictModel):
    text: str = Field(
        min_length=1,
        description="Plain text; maximum 30000 Unicode characters.",
        json_schema_extra={"maxLength": 30000},
    )
    annotator: ProviderName | None = None
    annotator_params: dict[str, Any] = Field(
        default_factory=dict,
        json_schema_extra={"default": {}},
        description=_MODEL_DESCRIPTION,
    )

    @model_validator(mode="after")
    def nonblank_input(self) -> "TitleRequest":
        if len(self.text) > 30_000:
            raise TextTooLargeError(details={"max_text_length": 30_000})
        if not self.text.strip():
            raise ValueError("text must not be blank")
        return self


class TitleMetadata(OperationMetadata):
    pass


class TitleResponse(StrictModel):
    title: str = Field(
        min_length=1,
        max_length=120,
        description="Single plain text line with a letter or number. No framing quotes or markup.",
    )
    metadata: TitleMetadata


TITLE_ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    status_code: {"model": ErrorEnvelope}
    for status_code in (400, 404, 413, 422, 500, 502, 503, 504)
}
