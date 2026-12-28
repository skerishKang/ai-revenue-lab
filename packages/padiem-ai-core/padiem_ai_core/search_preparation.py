from __future__ import annotations

from .grounding_runtime import (
    GroundingPolicy,
    GroundingRuntimeError,
    PreparedGrounding,
    fetch_evidence_pages,
    prepare_combined_grounding_context,
    prepare_official_confirmation_context,
    supplement_official_evidence,
)
from .source_quality import select_grounding_evidence
from .web_runtime import MAX_QUERY_CHARS, WebProvider, WebRuntimeError


async def prepare_search_grounding(
    web_provider: WebProvider,
    query: str,
    *,
    additional_system_context: str | None,
    max_total_context_chars: int,
    policy: GroundingPolicy | None = None,
    official_supplement: bool = True,
    fetch_pages: bool = False,
) -> PreparedGrounding:
    """Retrieve and prepare bounded search evidence without running synthesis.

    This is the shared pre-synthesis seam used by products that need progressive
    model streaming after retrieval. Retrieval and source-quality selection stay
    Core-owned; callers only receive the prepared, injection-safe evidence context.
    """

    if not isinstance(query, str):
        raise GroundingRuntimeError("invalid_tool_input", "query must be a string", 422)
    safe_query = query.strip()
    if not safe_query or len(safe_query) > MAX_QUERY_CHARS:
        raise GroundingRuntimeError(
            "invalid_tool_input",
            f"query must contain 1 to {MAX_QUERY_CHARS} characters",
            422,
        )

    resolved_policy = policy or GroundingPolicy()
    try:
        found = await web_provider.search(
            safe_query,
            limit=resolved_policy.max_simple_sources,
        )
    except WebRuntimeError as exc:
        raise GroundingRuntimeError(exc.code, exc.message, exc.status_code) from exc

    # #4469: the automatic grounding lane has no bounded marker, so a production
    # "no evidence" failure was indistinguishable from an empty provider result.
    # The marker names the failing stage without any user content.
    selection = select_grounding_evidence(
        safe_query,
        found,
        policy=resolved_policy.source_quality_policy,
        limit=resolved_policy.max_simple_sources,
    )
    # #9672: this lane is the Chat automatic-grounding path and used to skip
    # the official supplement entirely, so production Chat never searched the
    # institution hosts. Both lanes share the one supplementary search now.
    evidence, official_missing = await supplement_official_evidence(
        web_provider, safe_query, list(selection.evidence),
        policy=resolved_policy, enabled=official_supplement,
    )
    if fetch_pages:
        evidence = await fetch_evidence_pages(
            web_provider, evidence, policy=resolved_policy,
        )
    if not found:
        marker = "PROVIDER_EMPTY"
    elif not evidence:
        marker = "QUALITY_FILTER_REJECTED"
    else:
        marker = "QUALITY_SELECTED"
    print("GROUNDING_SEARCH_EVIDENCE=" + marker)
    if not evidence and official_missing:
        return prepare_official_confirmation_context(
            policy=resolved_policy,
            additional_system_context=additional_system_context,
            max_total_context_chars=max_total_context_chars,
        )
    return prepare_combined_grounding_context(
        evidence,
        additional_system_context=additional_system_context,
        max_total_context_chars=max_total_context_chars,
        policy=resolved_policy,
        max_sources=resolved_policy.max_simple_sources,
        official_missing_note=official_missing,
    )
