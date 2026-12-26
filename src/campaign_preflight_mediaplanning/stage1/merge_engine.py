import email.utils
import re
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

from utils.schema import (
    CanonicalCampaignPlan,
    ConflictValue,
    ContractTerms,
    CreativeSpec,
    DocumentExtraction,
    ExtraDiscoveredItem,
    FieldStatus,
    FrequencyCap,
    LineItem,
    PendingItem,
    ScopedGeoExclusion,
    SourceConflict,
    TrackingTag,
)

RESOLUTION_RULE = "Rank 1 Authorized Advertiser Amendment > Rank 2 Signed IO > Rank 3 Draft Plan"

_LEGAL_SUFFIX_RE = re.compile(
    r"\b(inc|incorporated|corp|corporation|llc|ltd|limited|co|company|plc|group|holdings|gmbh|sa|pty)\b",
    re.IGNORECASE,
)
_TITLE_STOPWORDS = {
    "vp", "svp", "evp", "avp", "director", "head", "chief", "cmo", "ceo", "cfo",
    "manager", "lead", "president", "officer", "marketing", "media", "growth",
    "brand", "digital", "global", "senior", "signed", "by", "s",
}


def _normalize_ts(raw_ts: Optional[str]) -> Optional[str]:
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


def _extract_emails(text: Optional[str]) -> Set[str]:
    if not text:
        return set()
    return {m.lower() for m in re.findall(r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+", text)}


def _extract_signer_name_tuples(raw_sig: str) -> List[Tuple[str, ...]]:
    """Extracts normalized person-name token tuples (e.g., ('jane', 'doe')) from an IO signature line."""
    cleaned = re.sub(r"<[^>]+>|\([^)]*\)|/s/", " ", raw_sig, flags=re.IGNORECASE)
    primary_segment = re.split(r"[,|\-–—]", cleaned)[0]
    tokens = [
        t for t in re.findall(r"[a-zA-Z]{2,}", primary_segment.lower())
        if t not in _TITLE_STOPWORDS
    ]
    return [tuple(tokens)] if len(tokens) >= 2 else ([] if not tokens else [(tokens[0],)])


def _matches_signer_name(sender_raw: str, signer_tuples: List[Tuple[str, ...]]) -> bool:
    if not sender_raw or not signer_tuples:
        return False
    display_part = re.sub(r"<[^>]+>", " ", sender_raw.lower())
    local_parts = [em.split("@", 1)[0] for em in _extract_emails(sender_raw)]
    candidate_tokens = set(re.findall(r"[a-z]{2,}", " ".join([display_part, *local_parts])))
    return any(all(tok in candidate_tokens for tok in tup) for tup in signer_tuples)


def _discover_authorized_signatories(
    extractions: List[DocumentExtraction],
    explicit_signatories: Optional[List[str]],
) -> Tuple[Set[str], List[Tuple[str, ...]], Set[str], bool]:
    """
    Returns (allowed_emails, io_signer_name_tuples, client_domain_slugs, requires_written_signatory).
    If explicit_signatories is supplied, enforces exact email matching.
    Otherwise auto-discovers advertiser signatory identity and domain from signed_io documents.
    """
    requires_sig = True
    io_signatory_texts: List[str] = []
    client_names: List[str] = []

    for ext in extractions:
        if ext.source_type == "signed_io":
            if ext.contract_terms and ext.contract_terms.change_control_requires_written_signatory is False:
                requires_sig = False
            if ext.sender_or_signatory:
                io_signatory_texts.append(ext.sender_or_signatory)
            if ext.client_name:
                client_names.append(ext.client_name)

    if explicit_signatories:
        return ({s.strip().lower() for s in explicit_signatories if s.strip()}, [], set(), True)

    io_emails: Set[str] = set()
    io_names: List[Tuple[str, ...]] = []
    for txt in io_signatory_texts:
        io_emails.update(_extract_emails(txt))
        io_names.extend(_extract_signer_name_tuples(txt))

    domain_slugs: Set[str] = set()
    for cname in client_names:
        stripped = _LEGAL_SUFFIX_RE.sub("", cname.lower())
        slug = re.sub(r"[^a-z0-9]", "", stripped)
        if len(slug) >= 3:
            domain_slugs.add(slug)

    return (io_emails, io_names, domain_slugs, requires_sig)


def _is_authorized_amendment(
    ext: DocumentExtraction,
    allowed_emails: Set[str],
    io_signer_names: List[Tuple[str, ...]],
    client_domain_slugs: Set[str],
    requires_sig: bool,
) -> bool:
    sender_raw = (ext.sender_or_signatory or "").lower()
    sender_emails = _extract_emails(sender_raw)

    if ext.source_type == "change_order":
        if allowed_emails and sender_emails:
            return bool(sender_emails & allowed_emails) and ext.has_signatory_evidence
        if io_signer_names and sender_raw:
            return _matches_signer_name(sender_raw, io_signer_names) and ext.has_signatory_evidence
        return ext.has_signatory_evidence

    if ext.source_type != "email":
        return False

    if any(tok in sender_raw for tok in ("agency", "adops", "traffick", "mediaplan")):
        if not (allowed_emails and (sender_emails & allowed_emails)):
            return False

    if allowed_emails:
        return bool(sender_emails & allowed_emails)

    if io_signer_names:
        name_ok = _matches_signer_name(sender_raw, io_signer_names)
        if not name_ok and requires_sig:
            return False
        if name_ok:
            if sender_emails and client_domain_slugs:
                domains = {em.split("@", 1)[-1] for em in sender_emails}
                return any(
                    slug[:4] in dom for slug in client_domain_slugs for dom in domains
                ) or ext.has_signatory_evidence
            return True

    if not requires_sig and ext.has_signatory_evidence:
        if sender_emails and client_domain_slugs:
            domains = {em.split("@", 1)[-1] for em in sender_emails}
            return any(slug[:4] in dom for slug in client_domain_slugs for dom in domains)
        return True

    return False


def _effective_rank(
    ext: DocumentExtraction,
    allowed_emails: Set[str],
    io_signer_names: List[Tuple[str, ...]],
    client_domain_slugs: Set[str],
    requires_sig: bool,
) -> int:
    """Rank 1: Authorized Amendment | Rank 2: Signed IO | Rank 3: Draft Plan | Rank 4: Unauthorized/Other."""
    if ext.source_type in {"change_order", "email"}:
        return (
            1
            if _is_authorized_amendment(
                ext, allowed_emails, io_signer_names, client_domain_slugs, requires_sig
            )
            else 4
        )
    if ext.source_type == "signed_io":
        return 2
    if ext.source_type == "draft_plan":
        return 3
    return 4


def _normalize_buy_type(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    low = re.sub(r"[^a-z0-9]", "", raw.lower())
    if "tcpa" in low or "targetcpa" in low:
        return "Target CPA"
    if "maxcpm" in low or "cpmmax" in low:
        return "Max CPM"
    if "maxcpv" in low or "cpvmax" in low:
        return "Max CPV"
    if "fixedcpm" in low or "cpmfixed" in low:
        return "Fixed CPM"
    if "lowestcost" in low or "auction" in low:
        return "Auction (Lowest Cost)"
    return raw.strip()


def _normalize_creative_format(fmt: Optional[str]) -> str:
    low = (fmt or "").strip().lower()
    if low in {"jpg", "jpeg", "png", "gif", "static", "image"}:
        return "image"
    if low in {"mp4", "mov", "video", "vast"}:
        return "video"
    return low


def _split_combined_creatives(specs: List[CreativeSpec]) -> List[CreativeSpec]:
    out: List[CreativeSpec] = []
    for sp in specs:
        fmt = (sp.format or "").strip()
        if "/" in fmt and all(
            p.strip().lower() in {"image", "video", "html5", "mp4", "static"} for p in fmt.split("/")
        ):
            parts = [p.strip() for p in fmt.split("/")]
            same_len = len(parts) == len(sp.dimensions)
            for idx, p in enumerate(parts):
                is_vid = p.lower() in {"video", "mp4"}
                dims = [sp.dimensions[idx]] if same_len else list(sp.dimensions)
                out.append(
                    CreativeSpec(
                        format=p,
                        dimensions=dims,
                        durations_sec=list(sp.durations_sec) if is_vid else [],
                        status=sp.status,
                        notes=sp.notes,
                    )
                )
        else:
            out.append(sp.model_copy(deep=True))
    return out


def _format_fcap(fc: Optional[FrequencyCap]) -> str:
    if fc is None:
        return "none"
    return f"count={fc.count} period='{fc.period}' unit='{fc.unit}'"


def _format_tracking(tags: List[TrackingTag]) -> str:
    if not tags:
        return "none"
    return ", ".join(f"{t.type}:{t.tag_id or 'PENDING'} ({t.status.value})" for t in tags)


def _pick_best_with_rank(candidates: List[Tuple[int, str, int, Any]]) -> Tuple[Optional[int], Any]:
    """Returns (winning_rank, winning_value); ties at top rank broken by newest timestamp, then doc order."""
    valid = [c for c in candidates if c[3] is not None]
    if not valid:
        return None, None
    best_rank = min(c[0] for c in valid)
    same_rank = [c for c in valid if c[0] == best_rank]
    same_rank.sort(key=lambda x: (x[1] or "", x[2]))
    return best_rank, same_rank[-1][3]


def _pick_best(candidates: List[Tuple[int, str, int, Any]]) -> Any:
    _, val = _pick_best_with_rank(candidates)
    return val


def _is_noisy_conflict(c: SourceConflict) -> bool:
    if c.field_path.endswith((".campaign_objective", ".target_audience_raw", ".pacing_type")):
        return True
    if any(v.source_file == "resolved_contract_header" for v in c.values):
        return True
    synonyms = {
        "tcpa": "targetcpa",
        "performancetargetcpa": "targetcpa",
        "cpmmax": "maxcpm",
        "cpmmaxcpm": "maxcpm",
        "cpvmax": "maxcpv",
        "cpvmaxcpv": "maxcpv",
        "fixedcpm": "cpmfixed",
        "auctionlowestcost": "lowestcostbidstrategy",
    }
    norm_vals = set()
    for v in c.values:
        token = re.sub(r"[^a-z0-9]", "", v.value.lower())
        norm_vals.add(synonyms.get(token, token))
    return len(norm_vals) <= 1


def _scope_matches_line(rule: ScopedGeoExclusion, li: LineItem) -> bool:
    if not rule.channels:
        return True
    scopes = {s.strip().lower() for s in rule.channels if s.strip()}
    return li.channel.value.lower() in scopes or li.platform.value.lower() in scopes


def polish_canonical_plan(plan: CanonicalCampaignPlan) -> CanonicalCampaignPlan:
    def _line_sort_key(idx_li: Tuple[int, LineItem]) -> Tuple[int, int, str]:
        idx, item = idx_li
        if item.line_number and str(item.line_number).isdigit():
            return (0, int(item.line_number), item.line_id)
        return (1, idx, item.line_id)

    plan.line_items = [li for _, li in sorted(enumerate(plan.line_items), key=_line_sort_key)]

    cleaned_conflicts: List[SourceConflict] = []
    for c in plan.cross_document_conflicts:
        dedup_vals: List[ConflictValue] = []
        seen_sv: Set[Tuple[str, str]] = set()
        for v in c.values:
            v.source_timestamp = _normalize_ts(v.source_timestamp)
            key = (v.source_file, v.value.strip())
            if key not in seen_sv:
                seen_sv.add(key)
                dedup_vals.append(v)
        c.values = dedup_vals
        if len(c.values) >= 2 and not _is_noisy_conflict(c):
            cleaned_conflicts.append(c)
    plan.cross_document_conflicts = cleaned_conflicts

    boilerplate_patterns = ("not for signature", "draft plan v", "target message analyzed", "verbal buffer")
    clean_notes: List[str] = []
    seen_notes: Set[str] = set()
    for n in plan.extraction_notes:
        s = n.strip()
        if not s or any(bp in s.lower() for bp in boilerplate_patterns):
            continue
        if s not in seen_notes:
            seen_notes.add(s)
            clean_notes.append(s)
    plan.extraction_notes = clean_notes

    return plan


def merge_extractions(
    extractions: List[DocumentExtraction],
    authorized_signatories: Optional[List[str]] = None,
) -> CanonicalCampaignPlan:
    if not extractions:
        raise ValueError("Cannot merge empty extractions list.")

    for ext in extractions:
        ext.source_timestamp = _normalize_ts(ext.source_timestamp)

    allowed_emails, io_signer_names, client_domain_slugs, requires_sig = _discover_authorized_signatories(
        extractions, authorized_signatories
    )

    ranked_docs: List[Tuple[int, str, int, DocumentExtraction]] = []
    warnings: List[str] = []
    for idx, ext in enumerate(extractions):
        r = _effective_rank(ext, allowed_emails, io_signer_names, client_domain_slugs, requires_sig)
        if ext.source_type in {"email", "change_order"} and r == 1 and not ext.source_timestamp:
            warnings.append(
                f"Authorized amendment '{ext.source_file}' has no Date header / timestamp; applied via Rank 1 precedence (confirm chronology with client)."
            )
        ranked_docs.append((r, ext.source_timestamp or "", idx, ext))

    def _header_rank(r: int, ext: DocumentExtraction) -> int:
        if ext.source_type == "email":
            return 4
        return r

    campaign_name = _pick_best([(_header_rank(r, e), ts, i, e.campaign_name) for r, ts, i, e in ranked_docs]) or "Unnamed Campaign"
    client_name = _pick_best([(_header_rank(r, e), ts, i, e.client_name) for r, ts, i, e in ranked_docs]) or "Unnamed Client"
    io_number = _pick_best([(_header_rank(r, e), ts, i, e.io_number) for r, ts, i, e in ranked_docs])
    currency = _pick_best([(_header_rank(r, e), ts, i, e.currency) for r, ts, i, e in ranked_docs if e.currency]) or "USD"
    total_budget = _pick_best([(_header_rank(r, e), ts, i, e.total_approved_budget_usd) for r, ts, i, e in ranked_docs])
    commission_pct = _pick_best([(r, ts, i, e.agency_commission_pct) for r, ts, i, e in ranked_docs if r <= 3])
    top_start_rank, top_start = _pick_best_with_rank([(r, ts, i, e.start_date) for r, ts, i, e in ranked_docs if r <= 3])
    top_end_rank, top_end = _pick_best_with_rank([(r, ts, i, e.end_date) for r, ts, i, e in ranked_docs if r <= 3])
    assets_due = _pick_best([(r, ts, i, e.assets_due_date) for r, ts, i, e in ranked_docs if r <= 3])

    merged_terms = ContractTerms(
        budget_variance_tolerance_pct=_pick_best(
            [(r, ts, i, e.contract_terms.budget_variance_tolerance_pct) for r, ts, i, e in ranked_docs if r <= 3 and e.contract_terms]
        ),
        make_good_shortfall_pct=_pick_best(
            [(r, ts, i, e.contract_terms.make_good_shortfall_pct) for r, ts, i, e in ranked_docs if r <= 3 and e.contract_terms]
        ),
        cancellation_notice_days=_pick_best(
            [(r, ts, i, e.contract_terms.cancellation_notice_days) for r, ts, i, e in ranked_docs if r <= 3 and e.contract_terms]
        ),
        payment_terms_days=_pick_best(
            [(r, ts, i, e.contract_terms.payment_terms_days) for r, ts, i, e in ranked_docs if r <= 3 and e.contract_terms]
        ),
        change_control_requires_written_signatory=requires_sig,
    )

    global_lp_cands = [(r, ts, i, e.global_landing_page_url, e) for r, ts, i, e in ranked_docs if r <= 3 and e.global_landing_page_url]
    best_global_lp: Optional[Tuple[int, str, int, str, DocumentExtraction]] = None
    if global_lp_cands:
        best_r = min(c[0] for c in global_lp_cands)
        same_r = sorted([c for c in global_lp_cands if c[0] == best_r], key=lambda x: (x[1], x[2]))
        best_global_lp = same_r[-1]

    global_exclusions: List[str] = []
    global_excl_sources: List[Tuple[int, str, DocumentExtraction, List[str]]] = []
    merged_scoped_exclusions: List[ScopedGeoExclusion] = []
    seen_scoped: Set[Tuple[Tuple[str, ...], Tuple[str, ...]]] = set()

    for r, ts, i, ext in sorted(ranked_docs, key=lambda x: (-x[0], x[1], x[2])):
        if r > 3:
            continue
        if ext.global_geo_exclusions:
            norm_states = [s.strip().upper() for s in ext.global_geo_exclusions if s.strip()]
            global_excl_sources.append((r, ts, ext, norm_states))
            for st in norm_states:
                if st not in global_exclusions:
                    global_exclusions.append(st)
        for sc in getattr(ext, "scoped_geo_exclusions", None) or []:
            st_tuple = tuple(sorted({s.strip().upper() for s in sc.states if s.strip()}))
            ch_tuple = tuple(sorted({c.strip().lower() for c in sc.channels if c.strip()}))
            if st_tuple and (st_tuple, ch_tuple) not in seen_scoped:
                seen_scoped.add((st_tuple, ch_tuple))
                merged_scoped_exclusions.append(
                    ScopedGeoExclusion(
                        states=list(st_tuple),
                        channels=list(ch_tuple),
                        source_note=sc.source_note or ext.source_file,
                    )
                )

    line_ids_ordered: List[str] = []
    per_line_docs: Dict[str, List[Tuple[int, str, int, DocumentExtraction, LineItem]]] = defaultdict(list)
    for r, ts, i, ext in ranked_docs:
        if r > 3:
            continue
        for li in ext.line_items:
            if li.line_id not in line_ids_ordered:
                line_ids_ordered.append(li.line_id)
            per_line_docs[li.line_id].append((r, ts, i, ext, li))

    has_signed_io = any(e.source_type == "signed_io" for _, _, _, e in ranked_docs)
    has_line_level_io = any(e.source_type == "signed_io" and len(e.line_items) > 0 for _, _, _, e in ranked_docs)
    for lid in line_ids_ordered:
        doc_types = {e.source_type for _, _, _, e, _ in per_line_docs[lid]}
        if has_line_level_io and doc_types == {"draft_plan"}:
            warnings.append(f"Line '{lid}' exists only in draft_plan and is absent from signed_io.")

    resolved_budgets: Dict[str, float] = {}
    delta_audit_values: Dict[str, List[ConflictValue]] = defaultdict(list)
    for lid in line_ids_ordered:
        b_val = _pick_best([(r, ts, i, li.allocated_budget_usd) for r, ts, i, _, li in per_line_docs[lid]])
        if b_val is not None:
            resolved_budgets[lid] = float(b_val)

    for r, ts, i, ext in sorted(ranked_docs, key=lambda x: (x[1], x[2])):
        if r != 1:
            continue
        for delta in ext.confirmed_budget_deltas:
            if not delta.is_confirmed or delta.delta_usd <= 0:
                continue
            if delta.from_line_id and delta.from_line_id in resolved_budgets:
                new_from = round(resolved_budgets[delta.from_line_id] - delta.delta_usd, 2)
                if delta.stated_from_result_usd is not None and abs(new_from - delta.stated_from_result_usd) <= 0.01:
                    new_from = delta.stated_from_result_usd
                resolved_budgets[delta.from_line_id] = new_from
                delta_audit_values[delta.from_line_id].append(
                    ConflictValue(
                        value=str(new_from),
                        source_file=ext.source_file,
                        source_type=ext.source_type,
                        source_timestamp=ext.source_timestamp,
                    )
                )
            if delta.to_line_id in resolved_budgets:
                new_to = round(resolved_budgets[delta.to_line_id] + delta.delta_usd, 2)
                if delta.stated_to_result_usd is not None and abs(new_to - delta.stated_to_result_usd) <= 0.01:
                    new_to = delta.stated_to_result_usd
                resolved_budgets[delta.to_line_id] = new_to
                delta_audit_values[delta.to_line_id].append(
                    ConflictValue(
                        value=str(new_to),
                        source_file=ext.source_file,
                        source_type=ext.source_type,
                        source_timestamp=ext.source_timestamp,
                    )
                )

    conflicts: List[SourceConflict] = []

    def _record_conflict(field_path: str, entries: List[ConflictValue], resolved_str: Optional[str], sev: str = "high") -> None:
        if len({e.value.strip() for e in entries}) >= 2:
            conflicts.append(
                SourceConflict(
                    field_path=field_path,
                    values=entries,
                    resolved_value=resolved_str,
                    resolution_rule=RESOLUTION_RULE,
                    severity=sev,  # type: ignore[arg-type]
                )
            )

    for fname, res_val, sev in (
        ("total_approved_budget_usd", total_budget, "critical"),
        ("start_date", top_start, "high"),
        ("end_date", top_end, "high"),
    ):
        cvals = [
            ConflictValue(
                value=str(getattr(e, fname)),
                source_file=e.source_file,
                source_type=e.source_type,
                source_timestamp=e.source_timestamp,
            )
            for r, _, _, e in ranked_docs
            if r <= 3 and getattr(e, fname) is not None
        ]
        if res_val is not None:
            _record_conflict(fname, cvals, str(res_val), sev)

    merged_lines: List[LineItem] = []
    io_baseline_by_line: Dict[str, Dict[str, Any]] = defaultdict(dict)

    for lid in line_ids_ordered:
        entries = per_line_docs[lid]
        sample_li = entries[0][4]
        platform = _pick_best([(r, ts, i, li.platform) for r, ts, i, _, li in entries]) or sample_li.platform
        channel = _pick_best([(r, ts, i, li.channel) for r, ts, i, _, li in entries]) or sample_li.channel
        line_num = _pick_best([(r, ts, i, li.line_number) for r, ts, i, _, li in entries])
        objective = _pick_best([(r, ts, i, li.campaign_objective) for r, ts, i, _, li in entries])
        buy_type = _normalize_buy_type(_pick_best([(r, ts, i, li.buy_type) for r, ts, i, _, li in entries]))
        bid_val = _pick_best([(r, ts, i, li.bid_value_usd) for r, ts, i, _, li in entries])
        daily_cap = _pick_best([(r, ts, i, li.daily_budget_cap_usd) for r, ts, i, _, li in entries])
        pacing = _pick_best([(r, ts, i, li.pacing_type) for r, ts, i, _, li in entries])

        # Never allow a lower-authority draft per-line flight date to override a higher-authority IO header flight date
        line_start_rank, raw_l_start = _pick_best_with_rank([(r, ts, i, li.start_date) for r, ts, i, _, li in entries])
        if top_start is not None and (
            raw_l_start is None
            or (top_start_rank is not None and line_start_rank is not None and top_start_rank < line_start_rank)
        ):
            l_start = top_start
        else:
            l_start = raw_l_start

        line_end_rank, raw_l_end = _pick_best_with_rank([(r, ts, i, li.end_date) for r, ts, i, _, li in entries])
        if top_end is not None and (
            raw_l_end is None
            or (top_end_rank is not None and line_end_rank is not None and top_end_rank < line_end_rank)
        ):
            l_end = top_end
        else:
            l_end = raw_l_end

        age_min = _pick_best([(r, ts, i, li.age_min) for r, ts, i, _, li in entries])
        age_max = _pick_best([(r, ts, i, li.age_max) for r, ts, i, _, li in entries])
        aud_raw = _pick_best([(r, ts, i, li.target_audience_raw) for r, ts, i, _, li in entries])
        utm_camp = _pick_best([(r, ts, i, li.utm_campaign) for r, ts, i, _, li in entries])
        utm_tmpl = _pick_best([(r, ts, i, li.utm_template) for r, ts, i, _, li in entries])

        line_lp_cands = [(r, ts, i, li.landing_page_url, e) for r, ts, i, e, li in entries if li.landing_page_url]
        all_lp_cands = list(line_lp_cands)
        if best_global_lp is not None:
            all_lp_cands.append(best_global_lp)
        lp_url = _pick_best([(r, ts, i, val) for r, ts, i, val, _ in all_lp_cands])

        geo_incl = _pick_best([(r, ts, i, li.geo_inclusions if li.geo_inclusions else None) for r, ts, i, _, li in entries]) or []

        temp_stub = LineItem(line_id=lid, platform=platform, channel=channel)
        line_excl_set: List[str] = []
        for r, ts, i, e, li in sorted(entries, key=lambda x: (-x[0], x[1], x[2])):
            for st in li.geo_exclusions:
                st_u = st.strip().upper()
                restricted_elsewhere = any(
                    st_u in sc.states and sc.channels and not _scope_matches_line(sc, temp_stub)
                    for sc in merged_scoped_exclusions
                )
                if not restricted_elsewhere and st_u not in line_excl_set:
                    line_excl_set.append(st_u)
        for st in global_exclusions:
            if st not in line_excl_set:
                line_excl_set.append(st)
        for sc in merged_scoped_exclusions:
            if _scope_matches_line(sc, temp_stub):
                for st in sc.states:
                    if st not in line_excl_set:
                        line_excl_set.append(st)

        fcap = _pick_best([(r, ts, i, li.frequency_cap) for r, ts, i, _, li in entries])
        if any(li.frequency_cap_status == FieldStatus.NOT_APPLICABLE for _, _, _, _, li in entries) and fcap is None:
            fcap_status = FieldStatus.NOT_APPLICABLE
        elif fcap is not None:
            fcap_status = FieldStatus.CONFIRMED
        else:
            fcap_status = FieldStatus.MISSING

        tags_by_type: Dict[str, Tuple[int, str, int, TrackingTag]] = {}
        for r, ts, i, e, li in entries:
            for t in li.tracking:
                prev = tags_by_type.get(t.type)
                if prev is None or (r < prev[0]) or (r == prev[0] and (ts, i) >= (prev[1], prev[2])):
                    tags_by_type[t.type] = (r, ts, i, t.model_copy(deep=True))
        merged_tracking = [v[3] for v in tags_by_type.values()]

        io_creatives = [
            _split_combined_creatives(li.creatives)
            for _, _, _, e, li in entries
            if e.source_type == "signed_io" and li.creatives
        ]
        draft_creatives = [
            _split_combined_creatives(li.creatives)
            for _, _, _, e, li in entries
            if e.source_type == "draft_plan" and li.creatives
        ]
        if io_creatives:
            merged_creatives = io_creatives[-1]
            if draft_creatives:
                for mc in merged_creatives:
                    if mc.status is None:
                        mc_fmt = _normalize_creative_format(mc.format)
                        mc_dims = tuple(sorted(mc.dimensions))
                        for dc in draft_creatives[-1]:
                            if dc.status is None:
                                continue
                            dc_fmt = _normalize_creative_format(dc.format)
                            dc_dims = tuple(sorted(dc.dimensions))
                            if (dc_fmt == mc_fmt and (not mc_dims or not dc_dims or dc_dims == mc_dims)) or (
                                mc_dims and dc_dims == mc_dims
                            ):
                                mc.status = dc.status
                                break
                        # Fallback if all draft specs on the line share a single uniform status (e.g., HTML5 sizes)
                        if mc.status is None:
                            same_fmt_statuses = {
                                dc.status
                                for dc in draft_creatives[-1]
                                if dc.status is not None and _normalize_creative_format(dc.format) == mc_fmt
                            }
                            if len(same_fmt_statuses) == 1:
                                mc.status = next(iter(same_fmt_statuses))
        elif draft_creatives:
            merged_creatives = draft_creatives[-1]
        else:
            merged_creatives = []

        final_budget = resolved_budgets.get(lid)

        merged_li = LineItem(
            line_id=lid,
            line_number=line_num,
            platform=platform,
            channel=channel,
            campaign_objective=objective,
            buy_type=buy_type,
            bid_value_usd=bid_val,
            allocated_budget_usd=final_budget,
            daily_budget_cap_usd=daily_cap,
            pacing_type=pacing,
            start_date=l_start,
            end_date=l_end,
            age_min=age_min,
            age_max=age_max,
            target_audience_raw=aud_raw,
            geo_inclusions=geo_incl,
            geo_exclusions=line_excl_set,
            frequency_cap=fcap,
            frequency_cap_status=fcap_status,
            landing_page_url=lp_url,
            utm_campaign=utm_camp,
            utm_template=utm_tmpl,
            tracking=merged_tracking,
            creatives=merged_creatives,
        )
        merged_lines.append(merged_li)

        # Capture Signed IO baseline (falling back to Draft Plan when Signed IO is a summary-only contract)
        baseline_entries = [
            (e, li) for _, _, _, e, li in entries if e.source_type == "signed_io"
        ] or [
            (e, li) for _, _, _, e, li in entries if e.source_type == "draft_plan"
        ]
        if baseline_entries:
            base_doc, base_li = baseline_entries[-1]
            base_end = (
                top_end
                if (base_doc.source_type == "draft_plan" and has_signed_io and top_end)
                else (base_li.end_date or top_end)
            )
            base_start = (
                top_start
                if (base_doc.source_type == "draft_plan" and has_signed_io and top_start)
                else (base_li.start_date or top_start)
            )
            io_baseline_by_line[lid] = {
                "allocated_budget_usd": base_li.allocated_budget_usd,
                "end_date": base_end,
                "start_date": base_start,
                "age_max": base_li.age_max,
                "geo_exclusions": sorted(
                    set(
                        [s.upper() for s in base_li.geo_exclusions]
                        + [s.upper() for s in base_doc.global_geo_exclusions]
                        + [
                            s.upper()
                            for sc in getattr(base_doc, "scoped_geo_exclusions", None) or []
                            if _scope_matches_line(sc, temp_stub)
                            for s in sc.states
                        ]
                    )
                ),
                "landing_page_url": base_li.landing_page_url or base_doc.global_landing_page_url,
                "frequency_cap": _format_fcap(base_li.frequency_cap),
                "tracking": _format_tracking(base_li.tracking),
            }

        # --- Log Per-Line Conflicts ---
        b_cvals = [
            ConflictValue(
                value=str(float(li.allocated_budget_usd)),
                source_file=e.source_file,
                source_type=e.source_type,
                source_timestamp=e.source_timestamp,
            )
            for _, _, _, e, li in entries
            if li.allocated_budget_usd is not None
        ] + delta_audit_values.get(lid, [])
        if final_budget is not None:
            _record_conflict(f"line_items[{lid}].allocated_budget_usd", b_cvals, str(final_budget), "critical")

        for dfld, dres in (("start_date", l_start), ("end_date", l_end)):
            d_cvals = []
            for _, _, _, e, li in entries:
                v = getattr(li, dfld) or getattr(e, dfld)
                if v:
                    d_cvals.append(
                        ConflictValue(
                            value=str(v),
                            source_file=e.source_file,
                            source_type=e.source_type,
                            source_timestamp=e.source_timestamp,
                        )
                    )
            if dres:
                _record_conflict(f"line_items[{lid}].{dfld}", d_cvals, str(dres), "high")

        for afld, ares in (("age_min", age_min), ("age_max", age_max)):
            a_cvals = [
                ConflictValue(
                    value=str(getattr(li, afld)),
                    source_file=e.source_file,
                    source_type=e.source_type,
                    source_timestamp=e.source_timestamp,
                )
                for _, _, _, e, li in entries
                if getattr(li, afld) is not None
            ]
            if ares is not None:
                _record_conflict(f"line_items[{lid}].{afld}", a_cvals, str(ares), "medium")

        g_cvals: List[ConflictValue] = []
        for _, _, _, e, li in entries:
            combined_doc_excl = sorted(
                set(
                    [s.upper() for s in li.geo_exclusions]
                    + [s.upper() for s in e.global_geo_exclusions]
                    + [
                        s.upper()
                        for sc in getattr(e, "scoped_geo_exclusions", None) or []
                        if _scope_matches_line(sc, temp_stub)
                        for s in sc.states
                    ]
                )
            )
            if combined_doc_excl or e.source_type == "signed_io":
                g_cvals.append(
                    ConflictValue(
                        value=str(combined_doc_excl),
                        source_file=e.source_file,
                        source_type=e.source_type,
                        source_timestamp=e.source_timestamp,
                    )
                )
        for r_g, _, e_g, _ in global_excl_sources:
            if e_g.source_type in {"email", "change_order"} and r_g == 1:
                g_cvals.append(
                    ConflictValue(
                        value=str(sorted(set(line_excl_set))),
                        source_file=e_g.source_file,
                        source_type=e_g.source_type,
                        source_timestamp=e_g.source_timestamp,
                    )
                )
        _record_conflict(f"line_items[{lid}].geo_exclusions", g_cvals, str(sorted(line_excl_set)), "high")

        lp_cvals = [
            ConflictValue(
                value=str(val),
                source_file=e.source_file,
                source_type=e.source_type,
                source_timestamp=e.source_timestamp,
            )
            for _, _, _, val, e in all_lp_cands
        ]
        if lp_url:
            _record_conflict(f"line_items[{lid}].landing_page_url", lp_cvals, str(lp_url), "high")

        fc_cvals: List[ConflictValue] = []
        has_amend_fcap = any(
            e.source_type in {"email", "change_order"} and li.frequency_cap is not None
            for _, _, _, e, li in entries
        )
        for _, _, _, e, li in entries:
            if li.frequency_cap is not None:
                fc_cvals.append(
                    ConflictValue(
                        value=_format_fcap(li.frequency_cap),
                        source_file=e.source_file,
                        source_type=e.source_type,
                        source_timestamp=e.source_timestamp,
                    )
                )
            elif has_amend_fcap and e.source_type in {"signed_io", "draft_plan"}:
                fc_cvals.append(
                    ConflictValue(
                        value="none",
                        source_file=e.source_file,
                        source_type=e.source_type,
                        source_timestamp=e.source_timestamp,
                    )
                )
        if fcap is not None:
            _record_conflict(f"line_items[{lid}].frequency_cap", fc_cvals, _format_fcap(fcap), "medium")

        tr_cvals = [
            ConflictValue(
                value=_format_tracking(li.tracking),
                source_file=e.source_file,
                source_type=e.source_type,
                source_timestamp=e.source_timestamp,
            )
            for _, _, _, e, li in entries
            if li.tracking
        ]
        if merged_tracking:
            _record_conflict(f"line_items[{lid}].tracking", tr_cvals, _format_tracking(merged_tracking), "high")

    applied_amendments: List[str] = []
    for m_li in merged_lines:
        lid = m_li.line_id
        base = io_baseline_by_line.get(lid, {})
        if base.get("allocated_budget_usd") is not None and m_li.allocated_budget_usd != base["allocated_budget_usd"]:
            applied_amendments.append(
                f"{lid}.allocated_budget_usd: ${base['allocated_budget_usd']:,.2f} -> ${m_li.allocated_budget_usd:,.2f}"
            )
        base_excl = base.get("geo_exclusions")
        if base_excl is not None and sorted(m_li.geo_exclusions) != base_excl:
            applied_amendments.append(f"{lid}.geo_exclusions: {base_excl} -> {sorted(m_li.geo_exclusions)}")
        if base.get("landing_page_url") and m_li.landing_page_url != base["landing_page_url"]:
            applied_amendments.append(f"{lid}.landing_page_url: {base['landing_page_url']} -> {m_li.landing_page_url}")
        if base.get("age_max") is not None and m_li.age_max != base["age_max"]:
            applied_amendments.append(f"{lid}.age_max: {base['age_max']} -> {m_li.age_max}")
        if base.get("frequency_cap") is not None and _format_fcap(m_li.frequency_cap) != base["frequency_cap"]:
            applied_amendments.append(f"{lid}.frequency_cap: {base['frequency_cap']} -> {_format_fcap(m_li.frequency_cap)}")
        if base.get("tracking") and base["tracking"] != "none" and _format_tracking(m_li.tracking) != base["tracking"]:
            applied_amendments.append(f"{lid}.tracking: {base['tracking']} -> {_format_tracking(m_li.tracking)}")

    draft_tag_ids: Dict[str, Set[str]] = defaultdict(set)
    for _, _, _, e in ranked_docs:
        if e.source_type == "draft_plan":
            for li in e.line_items:
                for t in li.tracking:
                    if t.tag_id:
                        draft_tag_ids[t.type].add(t.tag_id)
    for m_li in merged_lines:
        for t in m_li.tracking:
            if t.tag_id and draft_tag_ids.get(t.type) and t.tag_id not in draft_tag_ids[t.type]:
                old_ids = ", ".join(sorted(draft_tag_ids[t.type]))
                msg = f"Authorized amendment updated {t.type} ID to '{t.tag_id}' on {m_li.line_id} (draft plan lists '{old_ids}')."
                if msg not in warnings:
                    warnings.append(msg)

    pending_by_key: Dict[str, Tuple[int, str, int, PendingItem]] = {}
    for r, ts, i, ext in ranked_docs:
        is_auth = r == 1 or ext.source_type == "signed_io"
        for pi in ext.pending_items:
            if has_signed_io and ext.source_type == "draft_plan" and not is_auth:
                desc_low = f"{pi.topic_key} {pi.description}".lower()
                # Drop pre-signature draft budget-confirmation notes superseded by the Signed IO
                if ("confirm" in desc_low and "budget" in desc_low) or pi.topic_key in {
                    "client_confirmation",
                    "budget_confirmation",
                    "plan_approval",
                }:
                    continue
                pi_copy = pi.model_copy(deep=True, update={"blocks_launch": False})
            else:
                pi_copy = pi.model_copy(deep=True)

            pi_copy.source_file = ext.source_file
            pi_copy.source_timestamp = ext.source_timestamp
            pi_copy.authorized = is_auth
            prev = pending_by_key.get(pi_copy.topic_key)
            if prev is None:
                pending_by_key[pi_copy.topic_key] = (r, ts, i, pi_copy)
            else:
                prev_r, prev_ts, prev_i, prev_pi = prev
                if prev_pi.authorized and not is_auth:
                    continue
                if (is_auth and not prev_pi.authorized) or (r < prev_r) or (r == prev_r and (ts, i) >= (prev_ts, prev_i)):
                    pending_by_key[pi_copy.topic_key] = (r, ts, i, pi_copy)

    merged_pending = [v[3] for v in pending_by_key.values()]

    brand_safety_rules: List[str] = []
    unverifiable_reqs: List[str] = []
    extra_items: List[ExtraDiscoveredItem] = []
    seen_extras: Set[str] = set()

    for r, ts, i, ext in ranked_docs:
        if r > 3:
            continue
        for bsr in getattr(ext, "brand_safety_rules", None) or []:
            s = bsr.strip()
            if s and s not in brand_safety_rules:
                brand_safety_rules.append(s)
                seen_extras.add(re.sub(r"\s+", " ", s.lower()))
        for uvr in getattr(ext, "unverifiable_requirements", None) or []:
            s = uvr.strip()
            if s and s not in unverifiable_reqs:
                unverifiable_reqs.append(s)
                seen_extras.add(re.sub(r"\s+", " ", s.lower()))

    for r, ts, i, ext in ranked_docs:
        if r > 3:
            continue
        for item in ext.extra_discovered_items:
            norm_val = re.sub(r"\s+", " ", item.extracted_value.strip().lower())
            if norm_val in seen_extras:
                continue
            seen_extras.add(norm_val)
            icopy = item.model_copy(deep=True)
            icopy.source_file = ext.source_file
            icopy.approved = False
            extra_items.append(icopy)

    line_sum = round(sum(li.allocated_budget_usd or 0.0 for li in merged_lines), 2)
    if total_budget is not None:
        budget_ok = abs(line_sum - total_budget) <= 0.01
        budget_note = (
            f"OK: Sum=${line_sum:,.2f} matches IO=${total_budget:,.2f}"
            if budget_ok
            else f"MISMATCH: Sum=${line_sum:,.2f} vs IO=${total_budget:,.2f}"
        )
    else:
        budget_ok = True
        budget_note = f"No top-level IO cap stated; line sum=${line_sum:,.2f}"

    missing_inputs: List[str] = []
    for li in merged_lines:
        if not li.landing_page_url:
            missing_inputs.append(f"{li.line_id}: landing_page_url is missing")
        if li.frequency_cap is None and li.frequency_cap_status == FieldStatus.MISSING:
            missing_inputs.append(f"{li.line_id}: frequency_cap is missing")
        obj_low = (li.campaign_objective or "").lower()
        needs_conv_tag = any(k in obj_low for k in ("conversion", "sales", "lead", "purchase", "cpa", "roas"))
        if not li.tracking and needs_conv_tag:
            missing_inputs.append(f"{li.line_id}: conversion tracking tags are missing")
        for tag in li.tracking:
            if tag.status in {FieldStatus.MISSING, FieldStatus.PENDING}:
                missing_inputs.append(
                    f"{li.line_id}: tracking tag '{tag.type}' is {tag.status.value} (tag_id={tag.tag_id})"
                )

    all_notes = [n for _, _, _, e in ranked_docs for n in e.notes]

    plan = CanonicalCampaignPlan(
        campaign_name=campaign_name,
        client_name=client_name,
        io_number=io_number,
        currency=currency,
        total_approved_budget_usd=total_budget,
        agency_commission_pct=commission_pct,
        start_date=top_start,
        end_date=top_end,
        assets_due_date=assets_due,
        contract_terms=merged_terms,
        budget_check_passed=budget_ok,
        budget_check_note=budget_note,
        scoped_geo_exclusions=merged_scoped_exclusions,
        brand_safety_rules=brand_safety_rules,
        unverifiable_requirements=unverifiable_reqs,
        line_items=merged_lines,
        cross_document_conflicts=conflicts,
        applied_amendments=applied_amendments,
        warnings=warnings,
        pending_items=merged_pending,
        missing_inputs=missing_inputs,
        extra_discovered_items=extra_items,
        extraction_notes=all_notes,
    )
    return polish_canonical_plan(plan)