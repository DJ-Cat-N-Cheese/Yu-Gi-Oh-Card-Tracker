from typing import Dict, List, Optional, Protocol, runtime_checkable

from src.services.scanner.models import CandidatePrinting, FallbackSuggestion


@runtime_checkable
class FallbackRecognizer(Protocol):
    """
    Pluggable Tier 3 fallback recognizer interface (strictly async & optional).

    Default implementation is DisabledFallbackRecognizer (zero required downloads,
    100% offline local-first operation). Local VLM adapters (e.g. MLX / Ollama) or
    explicitly opted-in cloud VLM adapters can implement this protocol to enrich
    unresolved review-queue items without ever blocking live capture.
    """

    name: str
    is_local: bool

    async def identify(
        self,
        warped_jpeg: bytes,
        candidates: List[CandidatePrinting],
        roi_hints: Dict[str, str],
    ) -> Optional[FallbackSuggestion]:
        ...


class DisabledFallbackRecognizer:
    """Default no-op Tier 3 adapter preserving 100% offline local-first operation."""

    name: str = "disabled"
    is_local: bool = True

    async def identify(
        self,
        warped_jpeg: bytes,
        candidates: List[CandidatePrinting],
        roi_hints: Dict[str, str],
    ) -> Optional[FallbackSuggestion]:
        return None
