from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from translation_service.domain.models import ModelUsage


@dataclass(frozen=True)
class ProviderAnnotationRequest:
    text: str
    params: Mapping[str, Any]
    format_violation: str | None = None
    source_language: str | None = None


@dataclass(frozen=True)
class ProviderAnnotationResult:
    annotation: str
    usage: ModelUsage = field(default_factory=ModelUsage)


@dataclass(frozen=True)
class AnnotatorHealth:
    ready: bool


class AnnotatorProvider(Protocol):
    name: str

    def annotate(self, request: ProviderAnnotationRequest) -> ProviderAnnotationResult: ...

    def health(self) -> AnnotatorHealth: ...
