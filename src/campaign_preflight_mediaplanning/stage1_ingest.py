import argparse
import email.utils
import hashlib
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Union
import questionary

SRC_DIR = Path(__file__).resolve().parents[1]
PKG_DIR = Path(__file__).resolve().parent
for p in (str(SRC_DIR), str(PKG_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from models.pipeline_models import get_normalization_model
from campaign_preflight_mediaplanning.stage1.extractors import (
    ExtractedDocument,
    ExtractorRegistry,
    build_default_registry,
)
from campaign_preflight_mediaplanning.stage1.merge_engine import merge_extractions
from utils.llm_interface import BaseLLM
from utils.schema import CanonicalCampaignPlan, DocumentExtraction

PROMPT_PATH = SRC_DIR / "prompts" / "stage1_normalization.md"
CACHE_DIR = Path(".cache/stage1_extractions")

_HEADER_LINE_RE = re.compile(r"^[>\s]*(?:From|To|Cc|Bcc|Date|Sent|Subject):\s", re.IGNORECASE)
_MSG_BOUNDARY_RE = re.compile(
    r"(?m)^[>\s]*(?:"
    r"-{3,}\s*(?:Original Message|Forwarded message|Message\s*#?\d*)[^\n]*|"
    r"={3,}\s*(?:Message\s*#?\d*)[^\n]*|"
    r"\[?Message\s*#?\d+\]?[^\n]*|"
    r"On\s+(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun|[A-Z][a-z]{2,8})\b[^\n]+wrote:\s*|"
    r"From:\s[^\n]+"
    r")$"
)
_EMAIL_CONTENT_RE = re.compile(
    r"(?m)^[>\s]*From:\s+.+\n(?:[>\s]*(?:To|Cc|Bcc|Date|Sent|Subject):\s+.+\n?)+",
    re.IGNORECASE,
)


def normalize_timestamp_utc(raw_ts: Optional[str]) -> Optional[str]:
    """Converts RFC-2822 ('Tue, 8 Dec 2026 16:05:12 -0500') or ISO timestamps to UTC."""
    if not raw_ts:
        return None
    s = raw_ts.strip()
    if len(s) == 10 and s[4] == "-" and s[7] == "-":
        return s
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is not None:
            dt = dt.astimezone(timezone.utc)
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        pass
    try:
        dt = email.utils.parsedate_to_datetime(s)
        if dt.tzinfo is not None:
            dt = dt.astimezone(timezone.utc)
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    except Exception:
        return s


def _extract_header_date(msg_text: str) -> Optional[str]:
    for line in msg_text.splitlines():
        cleaned = line.lstrip("> ").strip()
        if cleaned.lower().startswith(("date:", "sent:")):
            _, _, val = cleaned.partition(":")
            return normalize_timestamp_utc(val.strip())
    return None


def _split_email_messages(markdown_text: str) -> List[str]:
    """Splits multi-message email threads chronologically (oldest=#msg_1, newest=#msg_N) without separating headers."""
    lines = markdown_text.splitlines()
    blocks: List[List[str]] = []
    current: List[str] = []
    in_header_block = False

    for line in lines:
        stripped = line.lstrip("> ").strip()
        is_header = bool(_HEADER_LINE_RE.match(line))
        is_boundary = bool(_MSG_BOUNDARY_RE.match(line))

        if is_boundary and not (is_header and in_header_block):
            if current and any(l.strip() for l in current):
                blocks.append(current)
            current = [line]
            in_header_block = True
            continue

        if is_header:
            in_header_block = True
        elif stripped == "":
            in_header_block = False

        current.append(line)

    if current and any(l.strip() for l in current):
        blocks.append(current)

    messages = ["\n".join(b).strip() for b in blocks if any(l.strip() for l in b)]
    if len(messages) <= 1:
        return [markdown_text]

    dated = [(idx, _extract_header_date(m) or "", m) for idx, m in enumerate(messages)]
    if dated[0][1] and dated[-1][1] and dated[0][1] > dated[-1][1]:
        dated.reverse()
    return [m for _, _, m in dated]


def _extract_cached(
    prompt: str,
    source_id: str,
    active_llm: BaseLLM,
    use_cache: bool = True,
) -> DocumentExtraction:
    schema_sig = json.dumps(DocumentExtraction.model_json_schema(), sort_keys=True)
    digest = hashlib.sha256((prompt + schema_sig).encode("utf-8")).hexdigest()[:20]
    cache_file = CACHE_DIR / f"{digest}.json"

    if use_cache and cache_file.exists():
        return DocumentExtraction.model_validate_json(cache_file.read_text(encoding="utf-8"))

    ext = active_llm.generate_structured(prompt, DocumentExtraction)
    ext.source_file = source_id
    if use_cache:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(json.dumps(ext.model_dump(mode="json"), indent=2), encoding="utf-8")
    return ext


def _normalize_extracted_doc(
    doc: ExtractedDocument,
    prompt_template: str,
    active_llm: BaseLLM,
    use_cache: bool = True,
) -> List[DocumentExtraction]:
    """Feeds ExtractedDocument into stage1_normalization.md, detecting email threads by content or provenance."""
    is_email_doc = (
        doc.source_type in {"email_thread", "client_reply", "approved_amendment"}
        or bool(_EMAIL_CONTENT_RE.search(doc.markdown_content))
    )

    if is_email_doc:
        messages = _split_email_messages(doc.markdown_content)
        if len(messages) > 1:
            results: List[DocumentExtraction] = []
            for idx, msg in enumerate(messages):
                msg_id = f"{doc.source_id}#msg_{idx + 1}"
                history = "\n\n---\n\n".join(messages[:idx]) if idx > 0 else "None"
                document_xml = (
                    f'<document source_file="{msg_id}" source_type="email_thread" '
                    f'authority_rank="{doc.authority_rank}" file_timestamp="{doc.timestamp or "unknown"}">\n'
                    f"<thread_history>\n{history}\n</thread_history>\n"
                    f"<target_message>\n{msg}\n</target_message>\n"
                    f"</document>"
                )
                ext = _extract_cached(
                    prompt_template.replace("{document_xml}", document_xml),
                    msg_id,
                    active_llm,
                    use_cache=use_cache,
                )
                ext.source_file = msg_id
                if ext.source_type not in {"email", "change_order"}:
                    ext.source_type = "email"
                header_ts = _extract_header_date(msg)
                ext.source_timestamp = header_ts or normalize_timestamp_utc(ext.source_timestamp)
                results.append(ext)
            return results

        # Single-message email file: enforce email source_type and parse Date header if present
        single_msg = messages[0]
        document_xml = (
            f'<document source_file="{doc.source_id}" source_type="email" '
            f'authority_rank="{doc.authority_rank}" file_timestamp="{doc.timestamp or "unknown"}">\n'
            f"{single_msg}\n"
            f"</document>"
        )
        ext = _extract_cached(
            prompt_template.replace("{document_xml}", document_xml),
            doc.source_id,
            active_llm,
            use_cache=use_cache,
        )
        ext.source_file = doc.source_id
        if ext.source_type not in {"email", "change_order"}:
            ext.source_type = "email"
        header_ts = _extract_header_date(single_msg)
        ext.source_timestamp = header_ts or normalize_timestamp_utc(ext.source_timestamp)
        return [ext]

    document_xml = (
        f'<document source_file="{doc.source_id}" source_type="{doc.source_type}" '
        f'authority_rank="{doc.authority_rank}" file_timestamp="{doc.timestamp or "unknown"}">\n'
        f"{doc.markdown_content}\n"
        f"</document>"
    )
    ext = _extract_cached(
        prompt_template.replace("{document_xml}", document_xml),
        doc.source_id,
        active_llm,
        use_cache=use_cache,
    )
    ext.source_file = doc.source_id
    ext.source_timestamp = doc.timestamp or normalize_timestamp_utc(ext.source_timestamp)
    return [ext]


def _run_hitl_extra_review(plan: CanonicalCampaignPlan) -> CanonicalCampaignPlan:
    if not plan.extra_discovered_items:
        return plan

    review = questionary.confirm(
        f"AI found {len(plan.extra_discovered_items)} extra specification(s) outside the standard schema. Would you like to look at them?"
    ).ask()

    if not review:
        return plan

    choices = [
        questionary.Choice(
            title=f"[{item.source_file}] {item.proposed_key}: {item.extracted_value} ({item.reason_important})",
            value=idx,
            checked=False,
        )
        for idx, item in enumerate(plan.extra_discovered_items)
    ]

    selected_indices = questionary.checkbox(
        "Select features to approve into the Unified JSON (↑/↓ to move, SPACE to toggle, ENTER to confirm):",
        choices=choices,
    ).ask()

    if selected_indices is not None:
        selected_set = set(selected_indices)
        for idx, item in enumerate(plan.extra_discovered_items):
            item.approved = idx in selected_set
            if item.approved:
                val = item.extracted_value.strip()
                if val not in plan.unverifiable_requirements and val not in plan.brand_safety_rules:
                    plan.unverifiable_requirements.append(val)
        print(f"✅ Approved {len(selected_set)} selected feature(s) in 'extra_discovered_items'!")

    return plan


def ingest_campaign_packet(
    input_dir: str | Path = "sample_data",
    output_path: str | Path = "unified_campaign_plan.json",
    authorized_signatories: Optional[List[str]] = None,
    extra_payloads: Optional[List[Dict[str, Any]]] = None,
    registry: Optional[ExtractorRegistry] = None,
    llm: Optional[BaseLLM] = None,
    interactive: bool = True,
    use_cache: bool = True,
) -> CanonicalCampaignPlan:
    folder = Path(input_dir)
    if not folder.exists() or not folder.is_dir():
        raise FileNotFoundError(f"Campaign input directory not found: {folder.resolve()}")

    active_registry = registry or build_default_registry()

    sources: List[Union[Path, str, Dict[str, Any]]] = [
        f for f in sorted(folder.iterdir()) if f.is_file() and active_registry.can_handle(f)
    ]
    if extra_payloads:
        sources.extend(p for p in extra_payloads if active_registry.can_handle(p))

    if not sources:
        raise ValueError(f"No supported campaign sources found in {folder.resolve()}")

    print(f"📥 Extracting {len(sources)} source(s) via ExtractorRegistry...")
    extracted_docs: List[ExtractedDocument] = active_registry.extract_all(sources)

    prompt_template = PROMPT_PATH.read_text(encoding="utf-8")
    active_llm = llm or get_normalization_model()

    extractions: List[DocumentExtraction] = []
    for doc in extracted_docs:
        print(f"   • Normalizing [{doc.source_type} | rank={doc.authority_rank}] {doc.source_id}...")
        extractions.extend(
            _normalize_extracted_doc(doc, prompt_template, active_llm, use_cache=use_cache)
        )

    out_file = Path(output_path)
    extractions_file = out_file.with_suffix(".extractions.json")
    extractions_file.write_text(
        json.dumps([e.model_dump(mode="json") for e in extractions], indent=2),
        encoding="utf-8",
    )

    print("⚙️  Merging documents & running deterministic reconciliation...")
    unified_plan = merge_extractions(
        extractions, authorized_signatories=authorized_signatories
    )

    if interactive:
        unified_plan = _run_hitl_extra_review(unified_plan)

    out_file.write_text(
        json.dumps(unified_plan.model_dump(mode="json"), indent=2),
        encoding="utf-8",
    )
    print(f"\n🎉 Stage 1 Complete! Unified JSON saved to '{out_file}'")
    return unified_plan


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Stage 1: Client-Agnostic Campaign Ingestion & Reconciliation")
    parser.add_argument("--input-dir", default="sample_data", help="Directory containing raw IO, plan, and email files")
    parser.add_argument("--output", default="unified_campaign_plan.json", help="Output path for merged CanonicalCampaignPlan JSON")
    parser.add_argument("--signatory", action="append", default=None, help="Authorized advertiser signatory email (repeatable; auto-discovered from IO if omitted)")
    parser.add_argument("--non-interactive", action="store_true", help="Skip interactive questionary HITL prompt")
    parser.add_argument("--no-cache", action="store_true", help="Bypass SHA-256 extraction cache and force fresh LLM calls")
    args = parser.parse_args()

    ingest_campaign_packet(
        input_dir=args.input_dir,
        output_path=args.output,
        authorized_signatories=args.signatory,
        interactive=not args.non_interactive,
        use_cache=not args.no_cache,
    )

#     # Run on Acme Cloud Corp (auto-discovers signatory from Signed IO; forces fresh extraction)
# uv run python src/campaign_preflight_mediaplanning/stage1_ingest.py --input-dir sample_data/exp1_gemini --output unified_campaign_plan_acme.json --no-cache

# # Run on Zenith Foods (with explicit signatory allowlist)
# uv run python src/campaign_preflight_mediaplanning/stage1_ingest.py --input-dir sample_data/zenith --output unified_campaign_plan_zenith.json --signatory priya.nair@zenithfoods.example --no-cache