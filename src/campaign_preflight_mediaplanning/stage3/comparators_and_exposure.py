import ast
import json
import re
import sys
from datetime import datetime
from functools import reduce
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

SRC_DIR = Path(__file__).resolve().parents[2]
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from utils.llm_interface import BaseLLM
from utils.schema import (
    CanonicalCampaignPlan,
    DiffFinding,
    Exposure,
    FieldStatus,
    LineItem,
    TextJudgeVerdict,
)
from campaign_preflight_mediaplanning.stage3.platform_parsers import AdaptedEntity

FORMULA_VERSION = "1.4.0"


def load_platform_config(config_path: Optional[str | Path] = None) -> Dict[str, Any]:
    default_path = Path(__file__).resolve().parents[3] / "config" / "platform_capabilities.json"
    path = Path(config_path) if config_path else default_path
    return json.loads(path.read_text(encoding="utf-8"))


def _days_inclusive(start_str: Optional[str], end_str: Optional[str]) -> int:
    if not start_str or not end_str:
        return 0
    try:
        d1 = datetime.strptime(start_str[:10], "%Y-%m-%d").date()
        d2 = datetime.strptime(end_str[:10], "%Y-%m-%d").date()
        return max((d2 - d1).days + 1, 1)
    except ValueError:
        return 0


def _format_tracking_list(tags: List[Any]) -> str:
    if not tags:
        return "none"
    return ", ".join(f"{t.type}:{t.tag_id or 'PENDING'}" for t in tags)


def _objective_requires_conversion_tag(objective: Optional[str]) -> bool:
    if not objective:
        return False
    low = objective.lower()
    if any(k in low for k in ("awareness", "reach", "branding", "view")):
        return False
    return any(k in low for k in ("conversion", "sales", "lead", "purchase", "acquisition", "cpa", "roas"))


def _effective_line_geo_exclusions(plan: CanonicalCampaignPlan, plan_line: LineItem) -> Set[str]:
    """
    Applies channel-scoped exclusions cleanly so a channel-specific footnote
    (e.g., social-only CA/NY) is never leaked onto Search or Display lines.
    """
    scoped_rules = getattr(plan, "scoped_geo_exclusions", None) or []
    if not scoped_rules:
        return set(plan_line.geo_exclusions)

    ch = plan_line.channel.value.lower()
    plat = plan_line.platform.value.lower()
    allowed: Set[str] = set()
    for rule in scoped_rules:
        rule_scopes = {s.lower() for s in rule.channels}
        if not rule_scopes or ch in rule_scopes or plat in rule_scopes:
            allowed.update(s.upper() for s in rule.states)
    return allowed


def expand_age_to_buckets(
    age_min: Optional[int],
    age_max: Optional[int],
    buckets: Optional[List[List[int]]],
) -> Set[Tuple[int, int]]:
    if age_min is None and age_max is None:
        return set()
    lo = age_min if age_min is not None else 18
    hi = age_max if age_max is not None else 100
    if not buckets:
        return {(lo, hi)}
    matched: Set[Tuple[int, int]] = set()
    for b_lo, b_hi in buckets:
        if b_hi >= lo and b_lo <= hi:
            matched.add((b_lo, b_hi))
    return matched


def _compute_age_leakage_share(
    exp_min: Optional[int],
    exp_max: Optional[int],
    act_min: Optional[int],
    act_max: Optional[int],
) -> float:
    """Computes proportional out-of-target age span share rather than a flat heuristic."""
    e_lo = exp_min if exp_min is not None else 18
    e_hi = exp_max if exp_max is not None else 65
    a_lo = act_min if act_min is not None else 18
    a_hi = act_max if act_max is not None else 65
    if a_hi < a_lo:
        return 0.15
    act_span = max(a_hi - a_lo + 1, 1)
    overlap_lo = max(e_lo, a_lo)
    overlap_hi = min(e_hi, a_hi)
    in_target = max(0, overlap_hi - overlap_lo + 1)
    out_of_target = max(0, act_span - in_target)
    return round(min(max(out_of_target / act_span, 0.05), 0.90), 4)


def detect_source_attribution(
    plan: CanonicalCampaignPlan,
    line_id: str,
    field_name: str,
    actual_val: Any,
) -> Tuple[str, Optional[str]]:
    """
    Client-agnostic source attribution:
      - 'unpropagated_amendment': platform retains pre-correction IO/Plan value despite a later email/change-order update.
      - 'stale_source': platform was built from a superseded IO or Draft Plan with no subsequent override.
    """
    candidates = [str(x).strip() for x in actual_val] if isinstance(actual_val, list) else [str(actual_val).strip()]
    target_paths = {f"line_items[{line_id}].{field_name}", field_name}

    for conflict in plan.cross_document_conflicts:
        if conflict.field_path not in target_paths:
            continue
        resolved_norm = str(conflict.resolved_value or "").strip()
        if any(c == resolved_norm for c in candidates):
            continue

        matched_sources: List[str] = []
        for cv in conflict.values:
            cv_norm = str(cv.value).strip()
            matched = any(c == cv_norm for c in candidates)
            if not matched and field_name == "geo_exclusions" and isinstance(actual_val, (list, set)):
                try:
                    parsed = ast.literal_eval(cv_norm)
                    matched = isinstance(parsed, (list, set)) and set(parsed) == set(actual_val)
                except Exception:
                    pass
            if matched and cv.source_type in {"signed_io", "draft_plan"}:
                label = "pre-amendment IO" if cv.source_type == "signed_io" else cv.source_type
                tag = f"{cv.source_file} ({label})"
                if tag not in matched_sources:
                    matched_sources.append(tag)

        if matched_sources:
            later_amendments = [
                v for v in conflict.values
                if str(v.value).strip() == resolved_norm and v.source_type not in {"signed_io", "draft_plan"}
            ]
            if later_amendments:
                amend = later_amendments[-1]
                ts_label = amend.source_timestamp or "undated amendment"
                return (
                    "unpropagated_amendment",
                    f"Amendment in {amend.source_file} ({ts_label}) not propagated; platform retains {' & '.join(matched_sources)}",
                )
            return ("stale_source", " & ".join(matched_sources))

    return ("unknown", None)


def compute_money_exposure(
    plan: CanonicalCampaignPlan,
    expected_budget: float,
    actual_budget: float,
    is_paused: bool = False,
) -> Optional[Exposure]:
    # Never default to another client's tolerance or commission: 0.0% when Hard Cap or unstated
    raw_tol = (
        plan.contract_terms.budget_variance_tolerance_pct
        if plan.contract_terms and plan.contract_terms.budget_variance_tolerance_pct is not None
        else 0.0
    )
    tolerance_pct = max(0.0, float(raw_tol))
    shortfall_pct_threshold = (
        plan.contract_terms.make_good_shortfall_pct
        if plan.contract_terms and plan.contract_terms.make_good_shortfall_pct is not None
        else 10.0
    )
    commission_pct = plan.agency_commission_pct  # None when not stated in contract

    if actual_budget > expected_budget:
        excess = actual_budget - expected_budget
        tol_amt = expected_budget * (tolerance_pct / 100.0)
        net_over = max(0.0, round(excess - tol_amt, 2))
        if net_over <= 0:
            return None
        tol_note = (
            f"Excess ${excess:,.2f} minus {tolerance_pct}% IO variance tolerance (${tol_amt:,.2f})."
            if tolerance_pct > 0
            else f"Excess ${excess:,.2f} with 0.0% variance tolerance (Hard Cap / no tolerance stated in IO)."
        )
        return Exposure(
            bucket="overspend",
            low_usd=net_over,
            expected_usd=net_over,
            high_usd=round(excess, 2),
            basis="exact",
            bearer="agency",
            assumptions=[
                tol_note,
                "Unbillable overage above contractual ceiling borne by agency.",
            ],
            formula_id="EXP_OVERSPEND_V1.4",
            formula_version=FORMULA_VERSION,
            is_latent_paused=is_paused,
        )

    if actual_budget < expected_budget:
        shortfall = round(expected_budget - actual_budget, 2)
        shortfall_pct = (shortfall / expected_budget * 100.0) if expected_budget > 0 else 0.0
        breach = shortfall_pct > shortfall_pct_threshold
        lost_fee = round(shortfall * (commission_pct / 100.0), 2) if commission_pct and commission_pct > 0 else None
        assumptions = [
            f"Budget shortfall is ${shortfall:,.2f} ({shortfall_pct:.1f}% vs {shortfall_pct_threshold:.1f}% make-good threshold — {'MAKE-GOOD BREACH' if breach else 'within threshold'}).",
        ]
        if lost_fee is not None:
            assumptions.append(f"Agency commission impact at {commission_pct}%: ${lost_fee:,.2f}.")
        else:
            assumptions.append("Agency commission rate: not stated in contract.")
        return Exposure(
            bucket="underdelivery",
            low_usd=shortfall,
            expected_usd=shortfall,
            high_usd=shortfall,
            basis="exact",
            bearer="client",
            assumptions=assumptions,
            formula_id="EXP_UNDERDELIVERY_V1.4",
            formula_version=FORMULA_VERSION,
            is_latent_paused=is_paused,
            make_good_breach=breach,
            estimated_commission_impact_usd=lost_fee,
        )
    return None


def compute_out_of_window_exposure(
    effective_platform_budget: float,
    approved_start: Optional[str],
    approved_end: Optional[str],
    actual_end: Optional[str],
    observed_platform_pacing: Optional[str] = None,
    is_paused: bool = False,
) -> Optional[Exposure]:
    if not approved_start or not approved_end or not actual_end or actual_end <= approved_end:
        return None
    approved_days = _days_inclusive(approved_start, approved_end)
    actual_days = _days_inclusive(approved_start, actual_end)
    extra_days = max(0, actual_days - approved_days)
    if actual_days <= 0 or extra_days <= 0:
        return None

    expected = round(effective_platform_budget * (extra_days / actual_days), 2)
    p_norm = (observed_platform_pacing or "").lower()
    if "even" in p_norm:
        low_mult, high_mult = 0.90, 1.10
        band_note = f"Observed platform pacing='{observed_platform_pacing}': ±10% sensitivity range around uniform daily pacing."
    elif "accel" in p_norm or "front" in p_norm:
        low_mult, high_mult = 0.30, 1.00
        band_note = f"Observed platform pacing='{observed_platform_pacing}': 0.30x–1.00x linear front-loaded ramp sensitivity."
    else:
        low_mult, high_mult = 0.75, 1.25
        band_note = "Platform pacing not exported: ±25% sensitivity range around uniform daily spend."

    return Exposure(
        bucket="out_of_window",
        low_usd=round(expected * low_mult, 2),
        expected_usd=expected,
        high_usd=round(min(effective_platform_budget, expected * high_mult), 2),
        basis="sensitivity",
        bearer="agency",
        assumptions=[
            f"Computed on configured platform budget (${effective_platform_budget:,.2f}) across {extra_days} extra days / {actual_days} platform days.",
            "Agency bears out-of-window spend because impressions served past the IO end date cannot be billed under contract terms.",
            band_note,
        ],
        formula_id="EXP_OUT_OF_WINDOW_V1.4",
        formula_version=FORMULA_VERSION,
        is_latent_paused=is_paused,
    )


def compute_off_target_geo_exposure(
    effective_platform_budget: float,
    delta_states: List[str],
    geo_priors: Dict[str, float],
    direction_label: str = "missing",
    actual_geo_share: Optional[float] = None,
    is_paused: bool = False,
) -> Optional[Exposure]:
    if not delta_states:
        return None
    if actual_geo_share is not None:
        share = min(max(actual_geo_share, 0.0), 1.0)
        basis = "exact"
        src_note = f"Empirical reporting geo share on platform spend (${effective_platform_budget:,.2f}): {share * 100:.1f}%."
        low_mult, high_mult = 1.0, 1.0
    else:
        shares = [geo_priors.get(code.upper(), geo_priors.get("DEFAULT_STATE", 0.02)) for code in delta_states]
        share = 1.0 - reduce(lambda acc, s: acc * (1.0 - s), shares, 1.0)
        basis = "estimated"
        low_mult, high_mult = 0.65, 1.40
        action_desc = (
            f"Missing exclusions {delta_states}"
            if direction_label == "missing"
            else f"Over-excluded states {delta_states} (blocked reach outside channel scope)"
        )
        src_note = (
            f"{action_desc}: US population prior ({share * 100:.1f}%) applied to platform budget (${effective_platform_budget:,.2f}); "
            f"0.65x–1.40x heuristic sensitivity range."
        )

    expected = round(effective_platform_budget * share, 2)
    return Exposure(
        bucket="off_target",
        low_usd=round(expected * low_mult, 2),
        expected_usd=expected,
        high_usd=round(min(effective_platform_budget, expected * high_mult), 2),
        basis=basis,  # type: ignore[arg-type]
        bearer="client",
        assumptions=[src_note],
        formula_id="EXP_OFF_TARGET_GEO_V1.4",
        formula_version=FORMULA_VERSION,
        is_latent_paused=is_paused,
    )


def apply_line_overlap_cap(effective_budget: float, findings: List[DiffFinding]) -> None:
    proportional = [
        f for f in findings
        if f.exposure and f.exposure.bucket in {"off_target", "out_of_window"} and effective_budget > 0
    ]
    if len(proportional) <= 1:
        return

    shares = [min(f.exposure.expected_usd / effective_budget, 1.0) for f in proportional if f.exposure]
    combined_share = 1.0 - reduce(lambda acc, s: acc * (1.0 - s), shares, 1.0)
    capped_total = round(effective_budget * combined_share, 2)
    raw_sum = sum(f.exposure.expected_usd for f in proportional if f.exposure)
    if raw_sum > capped_total and raw_sum > 0:
        scale = capped_total / raw_sum
        for f in proportional:
            if f.exposure:
                f.exposure.expected_usd = round(f.exposure.expected_usd * scale, 2)
                f.exposure.low_usd = round(f.exposure.low_usd * scale, 2)
                f.exposure.high_usd = round(min(effective_budget, f.exposure.high_usd * scale), 2)
                f.exposure.assumptions.append(
                    f"Overlap-adjusted via 1 - Π(1 - share) = {combined_share * 100:.1f}% cap (${capped_total:,.2f})."
                )


def judge_audience_text(
    plan_text: str,
    platform_text: str,
    llm: Optional[BaseLLM] = None,
    cache: Optional[Dict[str, TextJudgeVerdict]] = None,
) -> TextJudgeVerdict:
    cache_key = f"{plan_text.strip()}||{platform_text.strip()}"
    if cache is not None and cache_key in cache:
        return cache[cache_key]

    if llm is None:
        stop_words = {"in", "market", "and", "of", "the", "for", "plus", "aged", "age", "to"}
        p_tokens = {t for t in re.sub(r"[^a-z0-9]+", " ", plan_text.lower()).split() if t not in stop_words}
        a_tokens = {t for t in re.sub(r"[^a-z0-9]+", " ", platform_text.lower()).split() if t not in stop_words}
        if not p_tokens or not a_tokens:
            verdict_val = "cannot_tell"
        else:
            overlap = len(p_tokens & a_tokens) / max(len(p_tokens), len(a_tokens))
            if overlap >= 0.75:
                verdict_val = "equivalent"
            elif overlap == 0.0:
                verdict_val = "different"
            else:
                verdict_val = "cannot_tell"
        res = TextJudgeVerdict(
            verdict=verdict_val,  # type: ignore[arg-type]
            quoted_plan_evidence=plan_text,
            quoted_platform_evidence=platform_text,
            reasoning=f"Deterministic lexical similarity check ({len(p_tokens & a_tokens)}/{max(len(p_tokens), len(a_tokens), 1)} content tokens matched).",
        )
        if cache is not None:
            cache[cache_key] = res
        return res

    prompt = (
        "Compare the approved media plan audience description against the configured platform audience name.\n"
        "Return a directional verdict: 'equivalent', 'narrower' (platform restricts reach vs plan), "
        "'broader' (platform leaks outside plan), 'different', or 'cannot_tell'. Never output dollar amounts.\n\n"
        f"Plan Audience: {plan_text}\nPlatform Audience: {platform_text}\n"
    )
    res = llm.generate_structured(prompt, TextJudgeVerdict)
    if cache is not None:
        cache[cache_key] = res
    return res


def compare_line_against_platform(
    plan: CanonicalCampaignPlan,
    plan_line: LineItem,
    adapted: AdaptedEntity,
    platform_caps: Dict[str, Any],
    geo_priors: Dict[str, float],
    stage2_blocked_ids: Set[str],
    stage2_vague_audience_lines: Set[str],
    llm_judge: Optional[BaseLLM] = None,
    judge_cache: Optional[Dict[str, TextJudgeVerdict]] = None,
    empirical_geo_shares: Optional[Dict[str, float]] = None,
) -> Tuple[List[DiffFinding], List[str], int]:
    findings: List[DiffFinding] = []
    matched_fields: List[str] = []
    not_validatable = 0

    lid = plan_line.line_id
    plat_li = adapted.normalized_line
    ent = adapted.entity_path
    ent_status = adapted.entity_status if adapted.entity_status in {"ACTIVE", "PAUSED", "DRAFT"} else "UNKNOWN"
    is_paused = ent_status == "PAUSED"
    cap_key = f"{plan_line.platform.value}:{plan_line.channel.value}"
    caps = platform_caps.get(cap_key, {})

    def _add_not_validatable(
        field_name: str,
        expected_s: str,
        actual_s: str,
        comp: str,
        rc: str,
        category: str,
        reason: str,
    ) -> None:
        nonlocal not_validatable
        not_validatable += 1
        findings.append(
            DiffFinding(
                id=f"S3:{lid}:{field_name}:not_validatable",
                line_id=lid,
                field=field_name,
                expected=expected_s,
                actual=actual_s,
                comparator=comp,  # type: ignore[arg-type]
                direction="unknown",
                root_cause=rc,  # type: ignore[arg-type]
                status="not_validatable",
                not_validatable_category=category,  # type: ignore[arg-type]
                not_validatable_reason=reason,
                entity=ent,
                entity_status=ent_status,  # type: ignore[arg-type]
            )
        )

    # 1. MONEY: allocated_budget_usd
    exp_b = plan_line.allocated_budget_usd or 0.0
    act_b = plat_li.allocated_budget_usd
    effective_spend_budget = act_b if act_b is not None else exp_b

    if act_b is None:
        findings.append(
            DiffFinding(
                id=f"S3:{lid}:allocated_budget_usd",
                line_id=lid,
                field="allocated_budget_usd",
                expected=f"${exp_b:,.2f}",
                actual="None (Uncapped)",
                comparator="money",
                direction="over",
                root_cause="not_configured",
                status="mismatch",
                entity=ent,
                entity_status=ent_status,  # type: ignore[arg-type]
                exposure=Exposure(
                    bucket="overspend",
                    low_usd=0.0,
                    expected_usd=exp_b,
                    high_usd=exp_b,
                    basis="unbounded",
                    bearer="agency",
                    assumptions=["No lifetime budget cap set on platform entity; uncapped spend risk."],
                    formula_id="EXP_UNCAPPED_V1.4",
                    formula_version=FORMULA_VERSION,
                    is_uncapped=True,
                    is_latent_paused=is_paused,
                ),
            )
        )
    elif abs(act_b - exp_b) > 0.01:
        rc, src_attr = detect_source_attribution(plan, lid, "allocated_budget_usd", act_b)
        exp_obj = compute_money_exposure(plan, exp_b, act_b, is_paused=is_paused)
        if exp_obj is not None:
            findings.append(
                DiffFinding(
                    id=f"S3:{lid}:allocated_budget_usd",
                    line_id=lid,
                    field="allocated_budget_usd",
                    expected=f"${exp_b:,.2f}",
                    actual=f"${act_b:,.2f}",
                    comparator="money",
                    direction="over" if act_b > exp_b else "under",
                    root_cause=rc,  # type: ignore[arg-type]
                    source_attribution=src_attr,
                    status="mismatch",
                    entity=ent,
                    entity_status=ent_status,  # type: ignore[arg-type]
                    exposure=exp_obj,
                )
            )
        else:
            matched_fields.append("allocated_budget_usd")
    else:
        matched_fields.append("allocated_budget_usd")

    # 2. MONEY: bid_value_usd
    if plan_line.bid_value_usd is not None:
        if plat_li.bid_value_usd is None:
            _add_not_validatable(
                "bid_value_usd",
                f"${plan_line.bid_value_usd:,.2f}",
                "not_exported",
                "money",
                "export_gap",
                "export_gap",
                "Bid value omitted from platform snapshot export.",
            )
        elif abs(plan_line.bid_value_usd - plat_li.bid_value_usd) <= 0.001:
            matched_fields.append("bid_value_usd")
        else:
            findings.append(
                DiffFinding(
                    id=f"S3:{lid}:bid_value_usd",
                    line_id=lid,
                    field="bid_value_usd",
                    expected=f"${plan_line.bid_value_usd:,.2f}",
                    actual=f"${plat_li.bid_value_usd:,.2f}",
                    comparator="money",
                    direction="over" if plat_li.bid_value_usd > plan_line.bid_value_usd else "under",
                    root_cause="typo",
                    status="mismatch",
                    entity=ent,
                    entity_status=ent_status,  # type: ignore[arg-type]
                )
            )

    # 3. ENUM: pacing_type
    if plan_line.pacing_type:
        if plat_li.pacing_type and plat_li.pacing_type.lower() == plan_line.pacing_type.lower():
            matched_fields.append("pacing_type")
        elif not plat_li.pacing_type:
            _add_not_validatable(
                "pacing_type",
                plan_line.pacing_type,
                "not_exported",
                "enum",
                "export_gap",
                "export_gap",
                "Pacing setting omitted from platform snapshot export.",
            )
        else:
            findings.append(
                DiffFinding(
                    id=f"S3:{lid}:pacing_type",
                    line_id=lid,
                    field="pacing_type",
                    expected=plan_line.pacing_type,
                    actual=plat_li.pacing_type,
                    comparator="enum",
                    direction="different",
                    root_cause="platform_default",
                    status="mismatch",
                    entity=ent,
                    entity_status=ent_status,  # type: ignore[arg-type]
                )
            )

    # 4. DATE: start_date
    if plan_line.start_date:
        if not plat_li.start_date:
            _add_not_validatable(
                "start_date",
                plan_line.start_date,
                "not_exported",
                "date",
                "export_gap",
                "export_gap",
                "Start date omitted from platform snapshot export.",
            )
        elif plat_li.start_date == plan_line.start_date:
            matched_fields.append("start_date")
        else:
            rc, src_attr = detect_source_attribution(plan, lid, "start_date", plat_li.start_date)
            findings.append(
                DiffFinding(
                    id=f"S3:{lid}:start_date",
                    line_id=lid,
                    field="start_date",
                    expected=plan_line.start_date,
                    actual=plat_li.start_date,
                    comparator="date",
                    direction="under" if plat_li.start_date < plan_line.start_date else "over",
                    root_cause=rc,  # type: ignore[arg-type]
                    source_attribution=src_attr,
                    status="mismatch",
                    entity=ent,
                    entity_status=ent_status,  # type: ignore[arg-type]
                )
            )

    # 5. DATE: end_date
    if plan_line.end_date and plat_li.end_date and plat_li.end_date != plan_line.end_date:
        rc, src_attr = detect_source_attribution(plan, lid, "end_date", plat_li.end_date)
        oow_exp = compute_out_of_window_exposure(
            effective_spend_budget,
            plan_line.start_date,
            plan_line.end_date,
            plat_li.end_date,
            observed_platform_pacing=plat_li.pacing_type,
            is_paused=is_paused,
        )
        findings.append(
            DiffFinding(
                id=f"S3:{lid}:end_date",
                line_id=lid,
                field="end_date",
                expected=plan_line.end_date,
                actual=plat_li.end_date,
                comparator="date",
                direction="over" if plat_li.end_date > plan_line.end_date else "under",
                root_cause=rc,  # type: ignore[arg-type]
                source_attribution=src_attr,
                status="mismatch",
                entity=ent,
                entity_status=ent_status,  # type: ignore[arg-type]
                exposure=oow_exp,
            )
        )
    else:
        matched_fields.append("end_date")

    # 6. SET: geo_inclusions
    exp_incl = set(plan_line.geo_inclusions)
    act_incl = set(plat_li.geo_inclusions)
    if exp_incl == act_incl:
        matched_fields.append("geo_inclusions")
    else:
        findings.append(
            DiffFinding(
                id=f"S3:{lid}:geo_inclusions",
                line_id=lid,
                field="geo_inclusions",
                expected=str(sorted(exp_incl)),
                actual=str(sorted(act_incl)),
                comparator="set",
                direction="different",
                root_cause="not_configured",
                status="mismatch",
                entity=ent,
                entity_status=ent_status,  # type: ignore[arg-type]
            )
        )

    # 7. SET: geo_exclusions (neutral compliance text; handles missing + over-excluded states)
    exp_excl = _effective_line_geo_exclusions(plan, plan_line)
    act_excl = set(plat_li.geo_exclusions)
    missing_excl = sorted(exp_excl - act_excl)
    extra_excl = sorted(act_excl - exp_excl)

    if missing_excl:
        rc, src_attr = detect_source_attribution(plan, lid, "geo_exclusions", plat_li.geo_exclusions)
        emp_share = (
            sum(empirical_geo_shares.get(c, 0.0) for c in missing_excl)
            if empirical_geo_shares
            else None
        )
        geo_exp = compute_off_target_geo_exposure(
            effective_spend_budget, missing_excl, geo_priors, "missing", emp_share, is_paused=is_paused
        )
        findings.append(
            DiffFinding(
                id=f"S3:{lid}:geo_exclusions",
                line_id=lid,
                field="geo_exclusions",
                expected=str(sorted(exp_excl)),
                actual=str(sorted(act_excl)),
                comparator="set",
                direction="missing",
                root_cause=rc,  # type: ignore[arg-type]
                source_attribution=src_attr,
                compliance_flag=f"Contradicts instruction to exclude {missing_excl}",
                compliance_quantification="not quantified",
                status="mismatch",
                entity=ent,
                entity_status=ent_status,  # type: ignore[arg-type]
                exposure=geo_exp,
            )
        )
    elif extra_excl:
        geo_exp = compute_off_target_geo_exposure(
            effective_spend_budget, extra_excl, geo_priors, "over", None, is_paused=is_paused
        )
        findings.append(
            DiffFinding(
                id=f"S3:{lid}:geo_exclusions",
                line_id=lid,
                field="geo_exclusions",
                expected=str(sorted(exp_excl)),
                actual=str(sorted(act_excl)),
                comparator="set",
                direction="over",
                root_cause="scope_leakage",
                source_attribution=f"Channel-scoped exclusion {extra_excl} applied to {plan_line.channel.value} line outside footnote scope",
                status="mismatch",
                entity=ent,
                entity_status=ent_status,  # type: ignore[arg-type]
                exposure=geo_exp,
            )
        )
    else:
        matched_fields.append("geo_exclusions")

    # 8. RANGE: age_min / age_max with proportional out-of-target overlap math
    buckets = caps.get("age_buckets")
    exp_buckets = expand_age_to_buckets(plan_line.age_min, plan_line.age_max, buckets)
    act_buckets = expand_age_to_buckets(plat_li.age_min, plat_li.age_max, buckets)
    if exp_buckets and act_buckets and exp_buckets != act_buckets:
        broader = bool(act_buckets - exp_buckets)
        leak_share = _compute_age_leakage_share(
            plan_line.age_min, plan_line.age_max, plat_li.age_min, plat_li.age_max
        )
        expected_age_loss = round(effective_spend_budget * leak_share, 2)
        findings.append(
            DiffFinding(
                id=f"S3:{lid}:age_range",
                line_id=lid,
                field="age_range",
                expected=f"{plan_line.age_min}-{plan_line.age_max}",
                actual=f"{plat_li.age_min}-{plat_li.age_max}",
                comparator="range",
                direction="over" if broader else "under",
                root_cause="platform_default" if not plat_li.age_min else "unknown",
                status="mismatch",
                entity=ent,
                entity_status=ent_status,  # type: ignore[arg-type]
                exposure=Exposure(
                    bucket="off_target" if broader else "underdelivery",
                    low_usd=round(expected_age_loss * 0.70, 2),
                    expected_usd=expected_age_loss,
                    high_usd=round(min(effective_spend_budget, expected_age_loss * 1.30), 2),
                    basis="estimated",
                    bearer="client",
                    assumptions=[
                        f"Configured age span ({plat_li.age_min}-{plat_li.age_max}) places ~{leak_share * 100:.1f}% of bracket outside approved range ({plan_line.age_min}-{plan_line.age_max})."
                    ],
                    formula_id="EXP_AGE_RANGE_V1.4",
                    formula_version=FORMULA_VERSION,
                    is_latent_paused=is_paused,
                ),
            )
        )
    elif exp_buckets and act_buckets:
        matched_fields.append("age_range")

    # 9. ID: tracking tags (required only for conversion/performance objectives)
    requires_tag = _objective_requires_conversion_tag(plan_line.campaign_objective)
    pending_tag = any(t.status == FieldStatus.PENDING for t in plan_line.tracking)
    has_missing_required_tag = requires_tag and not any(t.tag_id for t in plan_line.tracking)

    if not requires_tag and not plan_line.tracking:
        _add_not_validatable(
            "tracking",
            "not_required (awareness)",
            _format_tracking_list(plat_li.tracking),
            "id",
            "not_configured",
            "platform_feasibility_limit",
            f"Campaign objective '{plan_line.campaign_objective}' does not require a conversion pixel.",
        )
    elif pending_tag or (lid in stage2_blocked_ids and not has_missing_required_tag):
        _add_not_validatable(
            "tracking",
            _format_tracking_list(plan_line.tracking),
            _format_tracking_list(plat_li.tracking),
            "id",
            "not_configured",
            "pending_or_vague_plan",
            "Tracking tag is not yet delivered/configured in Stage 1/Stage 2.",
        )
    elif has_missing_required_tag and not plat_li.tracking:
        findings.append(
            DiffFinding(
                id=f"S3:{lid}:tracking",
                line_id=lid,
                field="tracking",
                expected="Required conversion tracking tag",
                actual="none (untracked conversions)",
                comparator="id",
                direction="missing",
                root_cause="not_configured",
                status="mismatch",
                entity=ent,
                entity_status=ent_status,  # type: ignore[arg-type]
                exposure=Exposure(
                    bucket="measurement",
                    low_usd=0.0,
                    expected_usd=effective_spend_budget,
                    high_usd=effective_spend_budget,
                    basis="bounded",
                    bearer="client",
                    assumptions=[
                        f"Line optimizes for '{plan_line.campaign_objective}' without an active conversion tag (bounded by line spend)."
                    ],
                    formula_id="EXP_MEASUREMENT_V1.4",
                    formula_version=FORMULA_VERSION,
                    is_latent_paused=is_paused,
                ),
            )
        )
    else:
        exp_tags = {(t.type, t.tag_id) for t in plan_line.tracking if t.tag_id}
        act_tags = {(t.type, t.tag_id) for t in plat_li.tracking if t.tag_id}
        if exp_tags != act_tags:
            rc, src_attr = detect_source_attribution(
                plan,
                lid,
                "tracking",
                [f"{t.type}:{t.tag_id} (confirmed)" for t in plat_li.tracking],
            )
            findings.append(
                DiffFinding(
                    id=f"S3:{lid}:tracking",
                    line_id=lid,
                    field="tracking",
                    expected=_format_tracking_list(plan_line.tracking),
                    actual=_format_tracking_list(plat_li.tracking),
                    comparator="id",
                    direction="different",
                    root_cause=rc,  # type: ignore[arg-type]
                    source_attribution=src_attr,
                    status="mismatch",
                    entity=ent,
                    entity_status=ent_status,  # type: ignore[arg-type]
                    exposure=Exposure(
                        bucket="measurement",
                        low_usd=0.0,
                        expected_usd=effective_spend_budget,
                        high_usd=effective_spend_budget,
                        basis="bounded",
                        bearer="client",
                        assumptions=[
                            "Attribution/conversion measurement risk on unverified tag ID (bounded by line spend; not direct media loss)."
                        ],
                        formula_id="EXP_MEASUREMENT_V1.4",
                        formula_version=FORMULA_VERSION,
                        is_latent_paused=is_paused,
                    ),
                )
            )
        else:
            matched_fields.append("tracking")

    # 10. ID: landing_page_url
    if not plan_line.landing_page_url:
        _add_not_validatable(
            "landing_page_url",
            "None",
            str(plat_li.landing_page_url),
            "id",
            "not_configured",
            "pending_or_vague_plan",
            "Landing page URL missing in Stage 1 plan (blocked in Stage 2).",
        )
    else:
        if (plat_li.landing_page_url or "").rstrip("/") != plan_line.landing_page_url.rstrip("/"):
            rc, src_attr = detect_source_attribution(plan, lid, "landing_page_url", plat_li.landing_page_url)
            findings.append(
                DiffFinding(
                    id=f"S3:{lid}:landing_page_url",
                    line_id=lid,
                    field="landing_page_url",
                    expected=plan_line.landing_page_url,
                    actual=str(plat_li.landing_page_url),
                    comparator="id",
                    direction="different",
                    root_cause=rc,  # type: ignore[arg-type]
                    source_attribution=src_attr,
                    status="mismatch",
                    entity=ent,
                    entity_status=ent_status,  # type: ignore[arg-type]
                    exposure=Exposure(
                        bucket="off_target",
                        low_usd=round(effective_spend_budget * 0.5, 2),
                        expected_usd=effective_spend_budget,
                        high_usd=effective_spend_budget,
                        basis="bounded",
                        bearer="agency",
                        assumptions=["Traffic routed to wrong destination URL."],
                        formula_id="EXP_WRONG_URL_V1.4",
                        formula_version=FORMULA_VERSION,
                        is_latent_paused=is_paused,
                    ),
                )
            )
        else:
            matched_fields.append("landing_page_url")

    # 11. ENUM / CAPABILITY: frequency_cap (100% driven by platform_capabilities.json)
    obj_lower = (plan_line.campaign_objective or "").lower()
    supported_objs = caps.get("supported_fcap_objectives")
    supports_fcap = caps.get("supports_frequency_cap", True)
    if supported_objs is not None:
        supports_fcap = any(so.lower() in obj_lower for so in supported_objs)

    if not supports_fcap or plan_line.frequency_cap_status == FieldStatus.NOT_APPLICABLE:
        is_feasibility_conflict = plan_line.frequency_cap is not None and plan_line.frequency_cap_status != FieldStatus.NOT_APPLICABLE
        _add_not_validatable(
            "frequency_cap",
            f"{plan_line.frequency_cap.count}/{plan_line.frequency_cap.period}" if plan_line.frequency_cap else "not_applicable",
            f"{plat_li.frequency_cap.count}/{plat_li.frequency_cap.period}" if plat_li.frequency_cap else "none",
            "enum",
            "plan_feasibility" if is_feasibility_conflict else "not_configured",
            "platform_feasibility_limit",
            caps.get("reason_no_fcap", "Frequency capping not supported for this platform/objective."),
        )
    elif plan_line.frequency_cap:
        exp_fc = f"{plan_line.frequency_cap.count}/{plan_line.frequency_cap.period}"
        act_fc = (
            f"{plat_li.frequency_cap.count}/{plat_li.frequency_cap.period}"
            if plat_li.frequency_cap
            else "none"
        )
        if exp_fc != act_fc:
            rc, src_attr = detect_source_attribution(
                plan,
                lid,
                "frequency_cap",
                f"{plat_li.frequency_cap.count}/{plat_li.frequency_cap.period} per {plat_li.frequency_cap.unit}"
                if plat_li.frequency_cap
                else "none",
            )
            findings.append(
                DiffFinding(
                    id=f"S3:{lid}:frequency_cap",
                    line_id=lid,
                    field="frequency_cap",
                    expected=exp_fc,
                    actual=act_fc,
                    comparator="enum",
                    direction="over" if plat_li.frequency_cap and plat_li.frequency_cap.count > plan_line.frequency_cap.count else "different",
                    root_cause=rc if rc != "unknown" else "unpropagated_amendment",
                    source_attribution=src_attr or f"Plan/email requested {exp_fc}, platform configured as {act_fc}",
                    status="mismatch",
                    entity=ent,
                    entity_status=ent_status,  # type: ignore[arg-type]
                )
            )
        else:
            matched_fields.append("frequency_cap")

    # 12. TEXT JUDGE: audience name
    if lid in stage2_vague_audience_lines or not plan_line.target_audience_raw:
        _add_not_validatable(
            "target_audience",
            str(plan_line.target_audience_raw),
            str(plat_li.target_audience_raw),
            "text_judge",
            "not_configured",
            "pending_or_vague_plan",
            "Stage 2 flagged plan audience description as ambiguous/vague; cannot validate against platform name.",
        )
    elif plat_li.target_audience_raw:
        verdict = judge_audience_text(
            plan_line.target_audience_raw,
            plat_li.target_audience_raw,
            llm=llm_judge,
            cache=judge_cache,
        )
        if verdict.verdict in {"broader", "narrower", "different"}:
            findings.append(
                DiffFinding(
                    id=f"S3:{lid}:target_audience",
                    line_id=lid,
                    field="target_audience",
                    expected=plan_line.target_audience_raw,
                    actual=plat_li.target_audience_raw,
                    comparator="text_judge",
                    direction="over" if verdict.verdict == "broader" else ("under" if verdict.verdict == "narrower" else "different"),
                    root_cause="unknown",
                    source_attribution=verdict.reasoning,
                    status="mismatch",
                    entity=ent,
                    entity_status=ent_status,  # type: ignore[arg-type]
                    exposure=Exposure(
                        bucket="off_target" if verdict.verdict != "narrower" else "underdelivery",
                        low_usd=round(effective_spend_budget * 0.10, 2),
                        expected_usd=round(effective_spend_budget * 0.25, 2),
                        high_usd=round(effective_spend_budget * 0.50, 2),
                        basis="estimated",
                        bearer="client",
                        assumptions=[f"Audience judge verdict='{verdict.verdict}': {verdict.reasoning}"],
                        formula_id="EXP_AUDIENCE_JUDGE_V1.4",
                        formula_version=FORMULA_VERSION,
                        is_latent_paused=is_paused,
                    ),
                )
            )
        elif verdict.verdict == "cannot_tell":
            _add_not_validatable(
                "target_audience",
                plan_line.target_audience_raw,
                plat_li.target_audience_raw,
                "text_judge",
                "not_configured",
                "pending_or_vague_plan",
                f"Audience labels differ ('{plan_line.target_audience_raw}' vs '{plat_li.target_audience_raw}'); requires human confirmation ({verdict.reasoning}).",
            )
        else:
            matched_fields.append("target_audience")

    apply_line_overlap_cap(effective_spend_budget, findings)
    return findings, matched_fields, not_validatable