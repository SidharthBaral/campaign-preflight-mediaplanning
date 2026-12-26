import json
import re
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from utils.schema import CanonicalCampaignPlan, FieldStatus, Finding

VISUAL_CHANNELS = {"display", "video", "social", "ctv"}
VAGUE_BID_TYPES = {"performance", "standard", "auto", "automatic", "tbd"}
CHANNEL_ALIASES = {
    "youtube": "video",
    "yt": "video",
    "fb": "social",
    "ig": "social",
    "instagram": "social",
    "facebook": "social",
    "paid_social": "social",
    "adwords": "search",
    "sem": "search",
    "ott": "ctv",
}
_AGE_SPAN_RE = re.compile(r"\b(\d{2})\s*(?:-|–|—|to)\s*(\d{2})\b", re.IGNORECASE)


def _enum_str(val: Any) -> str:
    return val.value if hasattr(val, "value") else str(val)


def _load_platform_capabilities(config_path: Optional[str | Path] = None) -> Dict[str, Any]:
    default_path = Path(__file__).resolve().parents[3] / "config" / "platform_capabilities.json"
    path = Path(config_path) if config_path else default_path
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8")).get("platforms", {})
    return {}


def compute_days_to_launch(start_date_str: Optional[str], as_of_date_str: str) -> Optional[int]:
    if not start_date_str:
        return None
    return (date.fromisoformat(start_date_str[:10]) - date.fromisoformat(as_of_date_str[:10])).days


def _flight_days_inclusive(start_str: Optional[str], end_str: Optional[str]) -> int:
    if not start_str or not end_str:
        return 0
    try:
        d1 = date.fromisoformat(start_str[:10])
        d2 = date.fromisoformat(end_str[:10])
        return max((d2 - d1).days + 1, 0)
    except ValueError:
        return 0


def _offset_before_launch(start_date_str: Optional[str], days_before: int, fallback_as_of: str) -> Optional[str]:
    if not start_date_str:
        return fallback_as_of
    target = date.fromisoformat(start_date_str[:10]) - timedelta(days=days_before)
    floor = date.fromisoformat(fallback_as_of[:10])
    return max(target, floor).isoformat()


def _urgency_escalate(base_level: str, days_left: Optional[int]) -> str:
    """Escalates warnings to blockers when launch is <= 7 days away."""
    if days_left is not None and days_left <= 7 and base_level == "warning":
        return "blocker"
    return base_level


def _match_pending_topic_to_line(topic_key: str, plan: CanonicalCampaignPlan) -> Optional[str]:
    key_low = topic_key.lower()
    for li in plan.line_items:
        if li.line_id.lower() in key_low:
            return li.line_id
    for li in plan.line_items:
        ch = _enum_str(li.channel).lower()
        plat = _enum_str(li.platform).lower()
        if ch in key_low or plat in key_low:
            return li.line_id
    for alias, target_ch in CHANNEL_ALIASES.items():
        if re.search(rf"\b{re.escape(alias)}\b", key_low) or alias in key_low:
            matched = next((li.line_id for li in plan.line_items if _enum_str(li.channel).lower() == target_ch), None)
            if matched:
                return matched
    return None


def _objective_requires_conversion_tag(objective: Optional[str]) -> bool:
    if not objective:
        return False
    low = objective.lower()
    if any(k in low for k in ("awareness", "reach", "branding", "view")):
        return False
    return any(k in low for k in ("conversion", "purchase", "order", "lead", "sale", "acquisition", "cpa", "roas"))


def run_deterministic_rules(
    plan: CanonicalCampaignPlan,
    as_of_date: Optional[str] = None,
    config_path: Optional[str | Path] = None,
) -> List[Finding]:
    eval_date = as_of_date or date.today().isoformat()
    platform_caps = _load_platform_capabilities(config_path)

    findings: List[Finding] = []
    days_left = compute_days_to_launch(plan.start_date, eval_date)
    urgency_note = f" ({days_left} days until {plan.start_date} launch)" if days_left is not None else ""

    tag_sla_date = _offset_before_launch(plan.start_date, 5, eval_date)
    creative_sla_date = plan.assets_due_date or _offset_before_launch(plan.start_date, 7, eval_date)
    qa_sla_date = _offset_before_launch(plan.start_date, 3, eval_date)

    # R001: Line budgets must sum to total approved IO budget (when a top-level IO budget is stated)
    line_sum = round(sum(li.allocated_budget_usd or 0.0 for li in plan.line_items), 2)
    if plan.total_approved_budget_usd is not None:
        approved = plan.total_approved_budget_usd
        if not plan.budget_check_passed or abs(line_sum - approved) > 0.01:
            findings.append(
                Finding(
                    id="R001:campaign:total_approved_budget_usd",
                    layer="rule",
                    level="blocker",
                    line_id=None,
                    field_path="total_approved_budget_usd",
                    evidence=f"line_sum=${line_sum:,.2f} vs approved=${approved:,.2f}",
                    why=f"Allocated line budgets (${line_sum:,.2f}) do not match the Signed IO ceiling (${approved:,.2f}){urgency_note}.",
                    ask=(
                        f"Confirm whether line budgets should be adjusted to match the ${approved:,.2f} IO cap "
                        f"or if a written Change Order for ${line_sum:,.2f} will be issued."
                    ),
                    audience="client",
                    owner="Client",
                    needed_by=tag_sla_date,
                )
            )

    # R002: Campaign-level flight dates (end_date must not precede start_date)
    if plan.start_date and plan.end_date and date.fromisoformat(plan.end_date[:10]) < date.fromisoformat(plan.start_date[:10]):
        findings.append(
            Finding(
                id="R002:campaign:end_date",
                layer="rule",
                level="blocker",
                line_id=None,
                field_path="end_date",
                evidence=f"start_date={plan.start_date}, end_date={plan.end_date}",
                why="Campaign end date is earlier than start date.",
                ask=f"Confirm the intended campaign flight end date (currently {plan.end_date} vs. {plan.start_date} start).",
                audience="client",
                owner="Client",
                needed_by=tag_sla_date,
            )
        )

    # R003: Surface Stage 1 pending/on-hold items dynamically
    for p in plan.pending_items:
        if p.status == "cancelled":
            continue

        matched_line = _match_pending_topic_to_line(p.topic_key, plan)
        desc_low = f"{p.topic_key} {p.description}".lower()

        # Avoid duplicating R012 when pending item is a line-specific VAST tag
        if matched_line and "vast" in desc_low:
            continue

        if p.blocks_launch:
            findings.append(
                Finding(
                    id=f"R003:{matched_line or 'campaign'}:pending_items.{p.topic_key}",
                    layer="rule",
                    level="blocker",
                    line_id=matched_line,
                    field_path=f"pending_items[{p.topic_key}]",
                    evidence=p.description,
                    why=f"Blocking dependency '{p.topic_key}' is still pending{urgency_note}.",
                    ask=f"Please provide the confirmed resolution for '{p.topic_key}' ({p.description}).",
                    audience="client" if p.authorized else "internal",
                    owner="Client" if p.authorized else "Account Management",
                    needed_by=tag_sla_date,
                )
            )
        elif any(k in desc_low for k in ("legal", "t&c", "terms", "state", "exclusion", "compliance")):
            current_excl = sorted({st for li in plan.line_items for st in li.geo_exclusions})
            excl_note = ", ".join(current_excl) if current_excl else "none currently configured"
            findings.append(
                Finding(
                    id=f"R003:{matched_line or 'campaign'}:pending_items.{p.topic_key}",
                    layer="rule",
                    level="warning",
                    line_id=matched_line,
                    field_path=f"pending_items[{p.topic_key}]",
                    evidence=p.description,
                    why="Pending legal/compliance review may modify geographic or targeting exclusions before launch.",
                    ask=f"Are any additional exclusions required beyond [{excl_note}] once the review ('{p.description}') concludes?",
                    audience="client",
                    owner="Account Management",
                    needed_by=tag_sla_date,
                )
            )
        elif any(k in desc_low for k in ("uplift", "increase", "additional budget", "extra budget")):
            findings.append(
                Finding(
                    id=f"R003:{matched_line or 'campaign'}:pending_items.{p.topic_key}",
                    layer="rule",
                    level="info",
                    line_id=matched_line,
                    field_path=f"pending_items[{p.topic_key}]",
                    evidence=p.description,
                    why="Potential budget uplift is unconfirmed; funding source must be reconciled against the IO cap if approved.",
                    ask="Identify which placement funds this uplift if approved, or confirm if an IO Change Order will raise the total ceiling.",
                    audience="internal",
                    owner="Media Planning",
                    needed_by=tag_sla_date,
                )
            )
        else:
            findings.append(
                Finding(
                    id=f"R003:{matched_line or 'campaign'}:pending_items.{p.topic_key}",
                    layer="rule",
                    level="info",
                    line_id=matched_line,
                    field_path=f"pending_items[{p.topic_key}]",
                    evidence=p.description,
                    why=f"Item '{p.topic_key}' has status='{p.status}' and is held out of active trafficking.",
                    ask=None,
                    audience="internal",
                    owner="Account Management",
                    needed_by=tag_sla_date,
                )
            )

    # R004: Unapproved extra_discovered_items (excluding internal agency fee/margin notes and items already in typed rules)
    typed_rule_texts = {
        r.strip().lower()
        for r in ([*(getattr(plan, "brand_safety_rules", None) or []), *(getattr(plan, "unverifiable_requirements", None) or [])])
    }
    for ext in plan.extra_discovered_items:
        key_low = ext.proposed_key.lower()
        if any(tok in key_low for tok in ("fee", "margin", "internal", "commission")):
            continue
        if ext.extracted_value.strip().lower() in typed_rule_texts:
            continue
        if not ext.approved:
            findings.append(
                Finding(
                    id=f"R004:campaign:extra.{ext.proposed_key}",
                    layer="rule",
                    level=_urgency_escalate("warning", days_left),
                    line_id=None,
                    field_path=f"extra_discovered_items[{ext.proposed_key}]",
                    evidence=ext.extracted_value,
                    why=f"Discovered specification from {ext.source_file} is not yet approved or mapped into trafficking controls.",
                    ask=None,
                    audience="internal",
                    owner="Ad Ops",
                    needed_by=qa_sla_date,
                )
            )

    # R005: Consolidated campaign-level UTM template check
    missing_utm_lines = [li.line_id for li in plan.line_items if not li.utm_template and not li.utm_campaign]
    if missing_utm_lines:
        findings.append(
            Finding(
                id="R005:campaign:utm_template",
                layer="rule",
                level="warning",
                line_id=None,
                field_path="line_items[*].utm_template",
                evidence=f"Missing UTM template/campaign on {len(missing_utm_lines)} line(s): {', '.join(missing_utm_lines)}",
                why="Clickthrough URLs lack standardized UTM parameters for analytics attribution.",
                ask=None,
                audience="internal",
                owner="Ad Ops",
                needed_by=qa_sla_date,
            )
        )

    # R006: Post-IO amended landing page live & pixel readiness check (client-agnostic)
    amended_urls = sorted(
        {
            li.landing_page_url
            for li in plan.line_items
            if li.landing_page_url
            and any(
                c.field_path in {f"line_items[{li.line_id}].landing_page_url", "landing_page_url"}
                for c in plan.cross_document_conflicts
            )
        }
    )
    if amended_urls:
        url_list = ", ".join(amended_urls)
        findings.append(
            Finding(
                id="R006:campaign:landing_page_readiness",
                layer="rule",
                level="warning",
                line_id=None,
                field_path="line_items[*].landing_page_url",
                evidence=f"Amended destination URL(s): {url_list}",
                why="Destination URL was updated after initial planning/IO; live page resolution and tag firing must be verified prior to launch.",
                ask=f"Please confirm {url_list} will be live and verified with required tracking pixels firing prior to launch.",
                audience="client",
                owner="Client",
                needed_by=tag_sla_date,
            )
        )

    # R008: Creative assets delivery deadline check
    if plan.assets_due_date:
        days_to_asset_due = (date.fromisoformat(plan.assets_due_date[:10]) - date.fromisoformat(eval_date[:10])).days
        non_ready_creatives = [
            f"{li.line_id}:{c.format or 'creative'}({c.status})"
            for li in plan.line_items
            for c in li.creatives
            if c.status in {"in_production", "tbd", None}
        ]
        if non_ready_creatives and days_to_asset_due <= 7:
            lvl = "blocker" if days_to_asset_due < 0 else "warning"
            findings.append(
                Finding(
                    id="R008:campaign:assets_due_date",
                    layer="rule",
                    level=lvl,  # type: ignore[arg-type]
                    line_id=None,
                    field_path="assets_due_date",
                    evidence=f"assets_due_date={plan.assets_due_date} ({days_to_asset_due}d from as_of_date); unconfirmed={non_ready_creatives}",
                    why="Creative delivery deadline is approaching or past while one or more creative assets remain unconfirmed.",
                    ask=f"Confirm all final creative assets will be delivered by {plan.assets_due_date}.",
                    audience="client",
                    owner="Account Management",
                    needed_by=plan.assets_due_date,
                )
            )

    # R020: Contractual brand-safety rules, manual unverifiable requirements, undated email warnings & daily-cap ceiling check
    for idx, bsr in enumerate(getattr(plan, "brand_safety_rules", None) or [], start=1):
        findings.append(
            Finding(
                id=f"R020:campaign:brand_safety_{idx}",
                layer="rule",
                level="info",
                line_id=None,
                field_path=f"brand_safety_rules[{idx - 1}]",
                evidence=bsr,
                why="Contractual brand-safety / inventory exclusion must be manually configured and verified in platform UI.",
                ask=None,
                audience="internal",
                owner="Ad Ops",
                needed_by=qa_sla_date,
            )
        )

    for idx, uvr in enumerate(getattr(plan, "unverifiable_requirements", None) or [], start=1):
        findings.append(
            Finding(
                id=f"R020:campaign:manual_req_{idx}",
                layer="rule",
                level="info",
                line_id=None,
                field_path=f"unverifiable_requirements[{idx - 1}]",
                evidence=uvr,
                why="Custom contractual/execution requirement cannot be auto-verified from standard bulk exports; manual QA sign-off required.",
                ask=None,
                audience="internal",
                owner="Ad Ops",
                needed_by=qa_sla_date,
            )
        )

    for idx, warn in enumerate(getattr(plan, "warnings", None) or [], start=1):
        if "no date header" in warn.lower() or "timestamp" in warn.lower():
            findings.append(
                Finding(
                    id=f"R020:campaign:undated_amendment_{idx}",
                    layer="rule",
                    level="warning",
                    line_id=None,
                    field_path=f"warnings[{idx - 1}]",
                    evidence=warn,
                    why="Amendment email lacked an explicit Date header; chronology was inferred via Rank 1 signatory authority.",
                    ask=None,
                    audience="internal",
                    owner="Account Management",
                    needed_by=qa_sla_date,
                )
            )

    flight_days = _flight_days_inclusive(plan.start_date, plan.end_date)
    daily_cap_sum = sum(li.daily_budget_cap_usd or 0.0 for li in plan.line_items if li.daily_budget_cap_usd)
    if flight_days > 0 and daily_cap_sum > 0 and plan.total_approved_budget_usd:
        max_daily_exposure = round(daily_cap_sum * flight_days, 2)
        if max_daily_exposure > plan.total_approved_budget_usd * 1.05:
            findings.append(
                Finding(
                    id="R020:campaign:daily_cap_ceiling",
                    layer="rule",
                    level="warning",
                    line_id=None,
                    field_path="line_items[*].daily_budget_cap_usd",
                    evidence=(
                        f"sum(daily_caps)=${daily_cap_sum:,.2f}/day x {flight_days} days = ${max_daily_exposure:,.2f} "
                        f"vs. IO cap=${plan.total_approved_budget_usd:,.2f}"
                    ),
                    why="Configured daily caps alone allow spend well above the approved IO ceiling unless lifetime line budgets are strictly enforced.",
                    ask=None,
                    audience="internal",
                    owner="Ad Ops",
                    needed_by=qa_sla_date,
                )
            )

    # --- Per-Line Deterministic Rules (R010 - R019) ---
    for li in plan.line_items:
        ch = _enum_str(li.channel)
        plat = _enum_str(li.platform)
        cap_key = f"{plat}:{ch}"
        caps = platform_caps.get(cap_key, {})

        # R010: Line date ordering
        if li.start_date and li.end_date and date.fromisoformat(li.end_date[:10]) < date.fromisoformat(li.start_date[:10]):
            findings.append(
                Finding(
                    id=f"R010:{li.line_id}:end_date",
                    layer="rule",
                    level="blocker",
                    line_id=li.line_id,
                    field_path=f"line_items[{li.line_id}].end_date",
                    evidence=f"start={li.start_date}, end={li.end_date}",
                    why="Line end date precedes line start date.",
                    ask=None,
                    audience="internal",
                    owner="Media Planning",
                    needed_by=tag_sla_date,
                )
            )

        # R011: Destination landing page URL required
        if not li.landing_page_url:
            findings.append(
                Finding(
                    id=f"R011:{li.line_id}:landing_page_url",
                    layer="rule",
                    level="blocker",
                    line_id=li.line_id,
                    field_path=f"line_items[{li.line_id}].landing_page_url",
                    evidence="landing_page_url=None",
                    why=f"{plat} {ch} cannot be trafficked without a destination URL{urgency_note}.",
                    ask=f"Please provide the final destination URL for {plat} {ch}.",
                    audience="client",
                    owner="Client",
                    needed_by=tag_sla_date,
                )
            )

        # R012: CTV requires a confirmed VAST tag
        if ch == "ctv":
            vast_tags = [t for t in li.tracking if t.type == "vast" and t.status == FieldStatus.CONFIRMED and t.tag_id]
            if not vast_tags:
                findings.append(
                    Finding(
                        id=f"R012:{li.line_id}:tracking.vast",
                        layer="rule",
                        level="blocker",
                        line_id=li.line_id,
                        field_path=f"line_items[{li.line_id}].tracking",
                        evidence=str([t.model_dump(mode="json") for t in li.tracking]),
                        why=f"CTV line '{li.line_id}' requires a confirmed VAST tag ID before activation{urgency_note}.",
                        ask=f"Please share the confirmed VAST tag ID (or expected delivery ETA) for {plat} CTV.",
                        audience="client",
                        owner="Client",
                        needed_by=tag_sla_date,
                    )
                )

        # R013: Conversion/performance objectives require a confirmed tracking tag (skip CTV, gated by R012)
        if ch != "ctv" and _objective_requires_conversion_tag(li.campaign_objective):
            confirmed_tags = [t for t in li.tracking if t.status == FieldStatus.CONFIRMED and t.tag_id]
            if not confirmed_tags:
                findings.append(
                    Finding(
                        id=f"R013:{li.line_id}:tracking",
                        layer="rule",
                        level="blocker",
                        line_id=li.line_id,
                        field_path=f"line_items[{li.line_id}].tracking",
                        evidence=f"objective='{li.campaign_objective}', tracking={[t.model_dump(mode='json') for t in li.tracking]}",
                        why=f"Conversion objective ('{li.campaign_objective}') on '{li.line_id}' has no confirmed tracking pixel/event.",
                        ask=f"Confirm which conversion pixel/event ID should be attached to {plat} {ch}.",
                        audience="client",
                        owner="Client",
                        needed_by=tag_sla_date,
                    )
                )

        # R014: Config-driven frequency cap completeness & platform capability lint
        obj_low = (li.campaign_objective or "").lower()
        supported_objs = caps.get("supported_fcap_objectives")
        supports_fcap = caps.get("supports_frequency_cap", ch != "search")
        if supported_objs is not None:
            supports_fcap = any(so.lower() in obj_low for so in supported_objs)

        if not supports_fcap:
            # Lint conflict if the plan explicitly requested a frequency cap on an unsupported platform/objective
            if li.frequency_cap is not None and li.frequency_cap_status != FieldStatus.NOT_APPLICABLE:
                reason = caps.get("reason_no_fcap", f"{plat} {ch} does not support frequency capping for objective '{li.campaign_objective}'.")
                findings.append(
                    Finding(
                        id=f"R014:{li.line_id}:frequency_cap_feasibility",
                        layer="rule",
                        level="warning",
                        line_id=li.line_id,
                        field_path=f"line_items[{li.line_id}].frequency_cap",
                        evidence=f"requested={li.frequency_cap.count}/{li.frequency_cap.period}, objective='{li.campaign_objective}'",
                        why=f"Platform capability conflict: {reason}",
                        ask=None,
                        audience="internal",
                        owner="Media Planning",
                        needed_by=qa_sla_date,
                    )
                )
        elif li.frequency_cap_status != FieldStatus.CONFIRMED:
            findings.append(
                Finding(
                    id=f"R014:{li.line_id}:frequency_cap",
                    layer="rule",
                    level=_urgency_escalate("warning", days_left),
                    line_id=li.line_id,
                    field_path=f"line_items[{li.line_id}].frequency_cap",
                    evidence=f"frequency_cap_status='{_enum_str(li.frequency_cap_status)}'",
                    why=f"Placement '{li.line_id}' supports frequency capping under '{li.campaign_objective}' but none is confirmed.",
                    ask=f"Should we apply a frequency cap (e.g., 3/week or 3/day) on {plat} {ch}?",
                    audience="client",
                    owner="Client",
                    needed_by=qa_sla_date,
                )
            )

        # R015: Video/CTV lines with creatives specified require durations_sec
        if ch in {"video", "ctv"} and li.creatives:
            has_durations = any(len(c.durations_sec) > 0 for c in li.creatives)
            if not has_durations:
                findings.append(
                    Finding(
                        id=f"R015:{li.line_id}:creatives.durations_sec",
                        layer="rule",
                        level=_urgency_escalate("warning", days_left),
                        line_id=li.line_id,
                        field_path=f"line_items[{li.line_id}].creatives",
                        evidence=str([c.model_dump(mode="json") for c in li.creatives]),
                        why=f"{ch.upper()} line '{li.line_id}' is missing video spot durations (e.g., 15s / 30s).",
                        ask=f"Confirm video asset durations (15s, 30s, or both) for {plat} {ch}.",
                        audience="client",
                        owner="Client",
                        needed_by=creative_sla_date,
                    )
                )

        # R016: Client-agnostic internal consistency check between structured age_min/age_max and target_audience_raw
        if li.age_min is not None and li.age_max is not None and li.target_audience_raw:
            expected_age = f"{li.age_min}-{li.age_max}"
            for m in _AGE_SPAN_RE.finditer(li.target_audience_raw):
                raw_span = f"{int(m.group(1))}-{int(m.group(2))}"
                if raw_span != expected_age:
                    findings.append(
                        Finding(
                            id=f"R016:{li.line_id}:target_audience_raw",
                            layer="rule",
                            level="warning",
                            line_id=li.line_id,
                            field_path=f"line_items[{li.line_id}].target_audience_raw",
                            evidence=(
                                f"structured_age={expected_age} vs text_span='{raw_span}' "
                                f"in '{li.target_audience_raw}'"
                            ),
                            why=(
                                f"Audience text still references '{raw_span}' while structured age bounds "
                                f"resolved to {expected_age}; ensure traffickers configure {expected_age}."
                            ),
                            ask=None,
                            audience="internal",
                            owner="Ad Ops",
                            needed_by=qa_sla_date,
                        )
                    )
                    break

        # R018: Visual/social/video channels require creative specs
        if ch in VISUAL_CHANNELS and not li.creatives:
            findings.append(
                Finding(
                    id=f"R018:{li.line_id}:creatives",
                    layer="rule",
                    level=_urgency_escalate("warning", days_left),
                    line_id=li.line_id,
                    field_path=f"line_items[{li.line_id}].creatives",
                    evidence="creatives=[]",
                    why=f"Visual/video channel '{ch}' on '{li.line_id}' has no creative formats/dimensions specified{urgency_note}.",
                    ask=f"Confirm required ad formats and dimensions for {plat} {ch}.",
                    audience="client",
                    owner="Client",
                    needed_by=creative_sla_date,
                )
            )

        # R019: Vague bid strategy or in-production/TBD creative readiness tracking
        if li.buy_type and li.buy_type.strip().lower() in VAGUE_BID_TYPES and li.bid_value_usd is None:
            findings.append(
                Finding(
                    id=f"R019:{li.line_id}:buy_type",
                    layer="rule",
                    level="warning",
                    line_id=li.line_id,
                    field_path=f"line_items[{li.line_id}].buy_type",
                    evidence=f"buy_type='{li.buy_type}', bid_value_usd=None",
                    why=f"Bid strategy '{li.buy_type}' on '{li.line_id}' lacks a concrete bidding model or target cap.",
                    ask=None,
                    audience="internal",
                    owner="Media Planning",
                    needed_by=qa_sla_date,
                )
            )

        in_prod = [c for c in li.creatives if c.status in {"in_production", "tbd"}]
        if in_prod:
            summary = ", ".join(f"{c.format or 'Asset'} ({c.status})" for c in in_prod)
            findings.append(
                Finding(
                    id=f"R019:{li.line_id}:creative_status",
                    layer="rule",
                    level="info",
                    line_id=li.line_id,
                    field_path=f"line_items[{li.line_id}].creatives",
                    evidence=summary,
                    why=f"Creative assets on '{li.line_id}' are still marked {summary}.",
                    ask=None,
                    audience="internal",
                    owner="Account Management",
                    needed_by=creative_sla_date,
                )
            )

    return findings