import json
from collections import Counter
from typing import List
from utils.llm_interface import BaseLLM
from utils.schema import CanonicalCampaignPlan, ConstrainedLLMOutput, Finding, FreeTextSnippet


def extract_free_text_snippets(plan: CanonicalCampaignPlan) -> List[FreeTextSnippet]:
    """Extracts ONLY active line-level free-text fields (never already-resolved conflicts)."""
    snippets: List[FreeTextSnippet] = []

    for li in plan.line_items:
        if li.target_audience_raw:
            snippets.append(
                FreeTextSnippet(
                    line_id=li.line_id,
                    field_path=f"line_items[{li.line_id}].target_audience_raw",
                    text=li.target_audience_raw,
                )
            )
        for c_idx, c in enumerate(li.creatives):
            if c.notes:
                snippets.append(
                    FreeTextSnippet(
                        line_id=li.line_id,
                        field_path=f"line_items[{li.line_id}].creatives[{c_idx}].notes",
                        text=c.notes,
                    )
                )

    return snippets


def run_constrained_free_text_audit(
    plan: CanonicalCampaignPlan,
    prompt_template: str,
    active_llm: BaseLLM,
    consensus_runs: int = 2,
) -> List[Finding]:
    """Runs the LLM only on active free-text snippets and retains findings that repeat across runs."""
    snippets = extract_free_text_snippets(plan)
    if not snippets:
        return []

    prompt = prompt_template.format(
        snippets_json=json.dumps([s.model_dump() for s in snippets], indent=2)
    )

    runs: List[List[Finding]] = []
    for _ in range(max(1, consensus_runs)):
        out = active_llm.generate_structured(prompt, ConstrainedLLMOutput)
        runs.append(out.findings)

    if consensus_runs <= 1:
        kept = runs[0]
    else:
        counts = Counter(f.id for r in runs for f in r)
        seen_ids = set()
        kept = []
        for f in runs[0]:
            if counts[f.id] >= 2 and f.id not in seen_ids:
                seen_ids.add(f.id)
                kept.append(f)

    # Enforce hard guardrails: LLM findings are always advisory and never hard blockers
    for f in kept:
        f.layer = "llm"
        f.advisory = True
        if f.level == "blocker":
            f.level = "warning"

    return kept