from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from translation_service.domain.models import ModelUsage

INSUFFICIENT_CONTENT = "__INSUFFICIENT_CONTENT__"


@dataclass(frozen=True)
class ProviderTitleRequest:
    text: str
    params: Mapping[str, Any]
    format_violation: str | None = None


@dataclass(frozen=True)
class ProviderTitleResult:
    title: str
    usage: ModelUsage = field(default_factory=ModelUsage)


@runtime_checkable
class TitleProvider(Protocol):
    def title(self, request: ProviderTitleRequest) -> ProviderTitleResult: ...
