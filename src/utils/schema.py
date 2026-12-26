from enum import Enum
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, ConfigDict, Field

"""-----Schema for STAGE-1-----"""


class FieldStatus(str, Enum):
    CONFIRMED = "confirmed"
    PENDING = "pending"
    MISSING = "missing"
    NOT_APPLICABLE = "not_applicable"


class Platform(str, Enum):
    META = "META"
    GOOGLE = "GOOGLE"
    DV360 = "DV360"
    TIKTOK = "TIKTOK"
    LINKEDIN = "LINKEDIN"
    TTD = "TTD"
    OTHER = "OTHER"


class Channel(str, Enum):
    SEARCH = "search"
    VIDEO = "video"
    DISPLAY = "display"
    SOCIAL = "social"
    CTV = "ctv"
    OTHER = "other"


class FrequencyCap(BaseModel):
    count: int = Field(ge=1)
    period: Literal["day", "week", "month", "flight"]
    unit: Literal["user", "household"] = "user"


class TrackingTag(BaseModel):
    type: Literal["floodlight", "meta_pixel", "ga4", "vast", "other"]
    tag_id: Optional[str] = Field(
        default=None,
        description="Identifier string such as a pixel ID, Floodlight ID, or short GA4 event name ('purchase'). Leave null if pending or missing.",
    )
    status: FieldStatus = FieldStatus.MISSING


class CreativeSpec(BaseModel):
    format: Optional[str] = Field(
        default=None, description="e.g., 'HTML5', 'MP4', 'Image', 'Video'"
    )
    dimensions: List[str] = Field(
        default_factory=list,
        description="e.g., ['300x250', '728x90', '160x600', '320x50']",
    )
    durations_sec: List[int] = Field(default_factory=list, description="e.g., [15, 30]")
    status: Optional[Literal["received", "in_production", "tbd", "approved"]] = Field(
        default=None,
        description="Delivery/production readiness status ONLY if explicitly stated ('received', 'in_production', 'tbd', 'approved'); leave null if unstated.",
    )
    notes: Optional[str] = None


class ContractTerms(BaseModel):
    budget_variance_tolerance_pct: Optional[float] = Field(
        default=None,
        ge=0,
        description="Explicit budget overage tolerance %. Set 0.0 ONLY if contract states 'Hard Cap' / 'Do Not Exceed'; leave null if unstated.",
    )
    make_good_shortfall_pct: Optional[float] = Field(default=None, ge=0)
    cancellation_notice_days: Optional[int] = Field(default=None, ge=0)
    payment_terms_days: Optional[int] = Field(default=None, ge=0)
    change_control_requires_written_signatory: bool = True


class ScopedGeoExclusion(BaseModel):
    states: List[str] = Field(
        default_factory=list,
        description="2-letter postal/region codes excluded (e.g., ['CA', 'NY']).",
    )
    channels: List[str] = Field(
        default_factory=list,
        description="Lowercase channel or platform names this exclusion is restricted to (e.g., ['social'] or ['META']). Empty list means all channels.",
    )
    source_note: Optional[str] = None


class LineItem(BaseModel):
    line_id: str = Field(
        description="Canonical placement key combining platform_channel (and tactic slug if multiple lines share platform+channel), e.g., 'google_search', 'google_video', 'dv360_display', 'meta_social', 'dv360_ctv'."
    )
    line_number: Optional[str] = None
    platform: Platform
    channel: Channel
    campaign_objective: Optional[str] = None
    buy_type: Optional[str] = None
    bid_value_usd: Optional[float] = Field(default=None, ge=0)
    allocated_budget_usd: Optional[float] = Field(
        default=None,
        ge=0,
        description="Explicit line budget in USD. MUST be null in emails that only state relative transfers/deltas.",
    )
    daily_budget_cap_usd: Optional[float] = Field(default=None, ge=0)
    pacing_type: Optional[str] = None
    start_date: Optional[str] = Field(
        default=None, description="YYYY-MM-DD (only if stated per-line)"
    )
    end_date: Optional[str] = Field(
        default=None, description="YYYY-MM-DD (only if stated per-line)"
    )
    age_min: Optional[int] = Field(default=None, ge=13, le=100)
    age_max: Optional[int] = Field(default=None, ge=13, le=100)
    target_audience_raw: Optional[str] = None
    geo_inclusions: List[str] = Field(default_factory=list)
    geo_exclusions: List[str] = Field(default_factory=list)
    frequency_cap: Optional[FrequencyCap] = None
    frequency_cap_status: FieldStatus = FieldStatus.MISSING
    landing_page_url: Optional[str] = None
    utm_campaign: Optional[str] = None
    utm_template: Optional[str] = None
    tracking: List[TrackingTag] = Field(default_factory=list)
    creatives: List[CreativeSpec] = Field(default_factory=list)


class BudgetDelta(BaseModel):
    from_line_id: Optional[str] = None
    to_line_id: str
    delta_usd: float = Field(
        description="Positive USD amount shifted to to_line_id (and subtracted from from_line_id)."
    )
    stated_to_result_usd: Optional[float] = Field(
        default=None,
        description="If the message explicitly states the resulting target-line budget after the transfer, record that USD value for deterministic verification.",
    )
    stated_from_result_usd: Optional[float] = Field(
        default=None,
        description="If the message explicitly states the resulting source-line budget after the transfer, record that USD value for deterministic verification.",
    )
    reason: str
    is_confirmed: bool


class PendingItem(BaseModel):
    topic_key: str
    description: str
    status: Literal["pending", "on_hold", "cancelled"]
    blocks_launch: bool
    source_file: str
    source_timestamp: Optional[str] = None
    authorized: bool = False


class ExtraDiscoveredItem(BaseModel):
    proposed_key: str
    extracted_value: str
    source_file: str
    reason_important: str
    approved: bool = False


class DocumentExtraction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_file: str
    source_type: Literal["change_order", "signed_io", "email", "draft_plan", "other"]
    source_timestamp: Optional[str] = Field(
        default=None,
        description="ISO timestamp YYYY-MM-DDTHH:MM:SS±HH:MM or YYYY-MM-DD. Leave null if the document/email has no explicit date.",
    )
    sender_or_signatory: Optional[str] = Field(
        default=None,
        description="Email sender (Name <email@domain>) or Advertiser signatory name/email on the Signed IO.",
    )
    has_signatory_evidence: bool = Field(
        default=False,
        description="True ONLY if the document bears a formal advertiser signature block or is sent from an advertiser decision-maker.",
    )
    campaign_name: Optional[str] = None
    client_name: Optional[str] = None
    io_number: Optional[str] = None
    currency: str = "USD"
    total_approved_budget_usd: Optional[float] = Field(default=None, ge=0)
    agency_commission_pct: Optional[float] = Field(default=None, ge=0, le=100)
    start_date: Optional[str] = Field(
        default=None, description="YYYY-MM-DD (campaign-level only)"
    )
    end_date: Optional[str] = Field(
        default=None, description="YYYY-MM-DD (campaign-level only)"
    )
    assets_due_date: Optional[str] = Field(
        default=None,
        description="YYYY-MM-DD creative assets due deadline if stated",
    )
    contract_terms: Optional[ContractTerms] = None
    line_items: List[LineItem] = Field(default_factory=list)
    confirmed_budget_deltas: List[BudgetDelta] = Field(default_factory=list)
    global_geo_exclusions: List[str] = Field(
        default_factory=list,
        description="States/regions excluded across ALL channels campaign-wide. Do NOT put channel-specific footnote exclusions here.",
    )
    scoped_geo_exclusions: List[ScopedGeoExclusion] = Field(
        default_factory=list,
        description="Geo exclusions restricted to specific channels/platforms (e.g., 'Exclude NY and CA from paid social' -> states=['NY','CA'], channels=['social']).",
    )
    global_landing_page_url: Optional[str] = None
    brand_safety_rules: List[str] = Field(
        default_factory=list,
        description="Explicit content, app, inventory, or competitor adjacency blocks stated in this document.",
    )
    unverifiable_requirements: List[str] = Field(
        default_factory=list,
        description="Contractual or execution rules that cannot be verified from standard ad-server bulk exports (e.g., MRC viewability %, brand-lift studies, dynamic weather triggers).",
    )
    pending_items: List[PendingItem] = Field(default_factory=list)
    extra_discovered_items: List[ExtraDiscoveredItem] = Field(default_factory=list)
    notes: List[str] = Field(default_factory=list)


class ConflictValue(BaseModel):
    value: str
    source_file: str
    source_type: str
    source_timestamp: Optional[str] = None


class SourceConflict(BaseModel):
    field_path: str
    values: List[ConflictValue]
    resolved_value: Optional[str] = None
    resolution_rule: str
    severity: Literal["critical", "high", "medium", "low"]


class CanonicalCampaignPlan(BaseModel):
    campaign_name: str
    client_name: str
    io_number: Optional[str] = None
    currency: str = "USD"
    total_approved_budget_usd: Optional[float] = None
    agency_commission_pct: Optional[float] = None
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    assets_due_date: Optional[str] = None
    contract_terms: Optional[ContractTerms] = None
    budget_check_passed: bool = True
    budget_check_note: str = ""
    scoped_geo_exclusions: List[ScopedGeoExclusion] = Field(default_factory=list)
    brand_safety_rules: List[str] = Field(default_factory=list)
    unverifiable_requirements: List[str] = Field(default_factory=list)
    line_items: List[LineItem] = Field(default_factory=list)
    cross_document_conflicts: List[SourceConflict] = Field(default_factory=list)
    applied_amendments: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    pending_items: List[PendingItem] = Field(default_factory=list)
    missing_inputs: List[str] = Field(default_factory=list)
    extra_discovered_items: List[ExtraDiscoveredItem] = Field(default_factory=list)
    extraction_notes: List[str] = Field(default_factory=list)


"""-----Schema for STAGE-2-----"""


class Finding(BaseModel):
    id: str = Field(
        ...,
        description="Stable ID: '<rule_or_llm_id>:<line_id_or_campaign>:<field_path>'",
    )
    layer: Literal["rule", "llm"]
    level: Literal["blocker", "warning", "info"]
    advisory: bool = Field(
        default=False,
        description="True for LLM findings requiring human confirmation",
    )
    line_id: Optional[str] = None
    field_path: str
    evidence: str = Field(
        ..., description="Exact text or value that triggered the finding"
    )
    why: str
    ask: Optional[str] = Field(
        default=None, description="Direct, closed question for the client"
    )
    audience: Literal["client", "internal"]
    owner: Literal[
        "Ad Ops", "Account Management", "Media Planning", "Client"
    ] = "Account Management"
    needed_by: Optional[str] = Field(
        default=None, description="ISO date YYYY-MM-DD when resolution is needed"
    )
    status: Literal["open", "resolved", "waived"] = "open"
    waived_by: Optional[str] = None


class GateResult(BaseModel):
    campaign_name: str
    client_name: str
    io_number: Optional[str] = None
    plan_hash: str = Field(
        ...,
        description="SHA-256 prefix of the exact CanonicalCampaignPlan JSON audited",
    )
    as_of_date: str
    launch_date: Optional[str] = None
    days_to_launch: Optional[int] = None
    decision: Literal["pass", "pass_with_warnings", "partial_hold", "hold"]
    ready_lines: List[str] = Field(default_factory=list)
    blocked_lines: List[str] = Field(default_factory=list)
    newly_resolved_ids: List[str] = Field(default_factory=list)
    findings: List[Finding] = Field(default_factory=list)
    email_approval_banner: str = "PENDING HUMAN APPROVAL — DO NOT AUTO-SEND"
    client_email_subject: str
    client_email_body: str
    internal_tasks_by_owner: Dict[str, List[str]] = Field(default_factory=dict)


class FreeTextSnippet(BaseModel):
    line_id: Optional[str] = None
    field_path: str
    text: str


class ConstrainedLLMOutput(BaseModel):
    findings: List[Finding] = Field(default_factory=list)


"""----- Schema for Stage-3 -----"""


class Exposure(BaseModel):
    bucket: Literal[
        "overspend",
        "underdelivery",
        "off_target",
        "out_of_window",
        "measurement",
    ]
    low_usd: float
    expected_usd: float
    high_usd: float
    basis: Literal["exact", "bounded", "sensitivity", "estimated", "unbounded"]
    bearer: Literal["client", "agency", "unverified_owner"]
    assumptions: List[str] = Field(default_factory=list)
    formula_id: str
    formula_version: str = "1.4.0"
    is_uncapped: bool = False
    is_latent_paused: bool = False
    make_good_breach: bool = False
    estimated_commission_impact_usd: Optional[float] = None


class TextJudgeVerdict(BaseModel):
    verdict: Literal["equivalent", "narrower", "broader", "different", "cannot_tell"]
    quoted_plan_evidence: str
    quoted_platform_evidence: str
    reasoning: str


class DiffFinding(BaseModel):
    id: str
    line_id: Optional[str] = None
    field: str
    expected: str
    actual: str
    comparator: Literal[
        "money", "date", "set", "range", "id", "enum", "text_judge", "entity"
    ]
    direction: Literal["over", "under", "extra", "missing", "different", "unknown"]
    root_cause: Literal[
        "stale_source",
        "unpropagated_amendment",
        "export_gap",
        "plan_feasibility",
        "typo",
        "platform_default",
        "not_configured",
        "unplanned_entity",
        "scope_leakage",
        "unknown",
    ]
    source_attribution: Optional[str] = None
    related_finding_id: Optional[str] = None
    compliance_flag: Optional[str] = None
    compliance_quantification: Optional[str] = None
    status: Literal["mismatch", "match", "not_validatable"]
    not_validatable_category: Optional[
        Literal["export_gap", "pending_or_vague_plan", "platform_feasibility_limit"]
    ] = None
    not_validatable_reason: Optional[str] = None
    entity: str
    entity_status: Literal["ACTIVE", "PAUSED", "DRAFT", "UNKNOWN"] = "ACTIVE"
    exposure: Optional[Exposure] = None


class BucketSummary(BaseModel):
    bucket: str
    tier: Literal["direct_financial_loss", "attribution_risk"]
    finding_count: int
    active_low_usd: float
    active_expected_usd: float
    active_high_usd: float
    latent_paused_expected_usd: float = 0.0
    client_expected_usd: float
    agency_expected_usd: float
    unverified_expected_usd: float = 0.0
    notes: List[str] = Field(default_factory=list)


class RootCauseSummary(BaseModel):
    root_cause: str
    source_detail: str
    finding_count: int
    affected_lines: List[str] = Field(default_factory=list)
    finding_ids: List[str] = Field(default_factory=list)
    active_direct_loss_usd: float = 0.0
    latent_paused_loss_usd: float = 0.0
    attribution_risk_usd: float = 0.0
    loss_share_pct: float = 0.0
    summary: str


class AmendmentPropagationItem(BaseModel):
    amendment_key: str
    description: str
    status: Literal["applied", "missed", "partial"]
    linked_finding_ids: List[str] = Field(default_factory=list)
    evidence: str


class CoverageReport(BaseModel):
    field_checks_evaluated: int
    matched_count: int
    field_mismatch_count: int
    not_validatable_count: int
    not_validatable_by_category: Dict[str, int] = Field(default_factory=dict)
    unplanned_entity_count: int = 0
    unchecked_contractual_controls: List[str] = Field(default_factory=list)
    summary_text: str
    matched_fields_by_line: Dict[str, List[str]] = Field(default_factory=dict)
    not_validatable_breakdown: Dict[str, int] = Field(default_factory=dict)


class PlatformSnapshot(BaseModel):
    platform: Literal[
        "GOOGLE", "DV360", "META", "TIKTOK", "LINKEDIN", "TTD", "OTHER"
    ]
    account_id: str
    account_timezone: str = "America/New_York"
    currency: str = "USD"
    budget_basis: Literal["gross", "net"] = "gross"
    snapshot_timestamp: str
    export_includes_paused: bool = True
    export_date_range_complete: bool = True
    raw_entities: List[Dict[str, Any]] = Field(default_factory=list)


class Stage3VerificationReport(BaseModel):
    campaign_name: str
    client_name: str
    io_number: Optional[str] = None
    plan_hash: Optional[str] = None
    verification_mode: Literal["pre_launch", "post_day_one_drift"] = "pre_launch"
    recommended_mode: Literal["pre_launch", "post_day_one_drift"] = "pre_launch"
    stage2_decision: str
    gate_contradiction_alert: Optional[str] = None
    total_active_direct_loss_usd: float = 0.0
    verified_active_direct_loss_usd: float = 0.0
    unverified_active_direct_loss_usd: float = 0.0
    total_latent_paused_loss_usd: float = 0.0
    total_attribution_risk_usd: float = 0.0
    active_compliance_flag_count: int = 0
    snapshot_metadata: List[Dict[str, Any]] = Field(default_factory=list)
    export_warnings: List[str] = Field(default_factory=list)
    coverage: CoverageReport
    amendment_propagation: List[AmendmentPropagationItem] = Field(default_factory=list)
    root_cause_summary: List[RootCauseSummary] = Field(default_factory=list)
    exposure_by_bucket: List[BucketSummary] = Field(default_factory=list)
    findings: List[DiffFinding] = Field(default_factory=list)


"""----- Schema for Stage-4 -----"""


class RemediationAction(BaseModel):
    action_id: str
    safety_class: Literal[
        "PAUSE_IMMEDIATELY",
        "READY_FOR_PATCH",
        "BLOCKED_ON_DECISION",
        "MANUAL_QA_CHECK",
    ]
    approval_status: Literal[
        "approved",
        "staged_pending_human",
        "deferred_to_human",
        "rejected",
    ] = "staged_pending_human"
    approved_by: Optional[str] = None
    platform: str
    account_id: Optional[str] = None
    entity_path: str
    entity_name: Optional[str] = None
    line_id: Optional[str] = None
    target_field: str
    current_platform_value: str
    proposed_patch_value: str
    patch_payload: Optional[Any] = Field(
        default=None,
        description="Typed value applied during in-memory dry-run simulation.",
    )
    finding_exposure_usd: float = 0.0
    exposure_tier: Optional[
        Literal["direct_financial_loss", "attribution_risk", "none"]
    ] = "none"
    linked_finding_ids: List[str] = Field(default_factory=list)
    rationale: str


class ExposureDeltaSummary(BaseModel):
    before_active_direct_loss_usd: float
    after_active_direct_loss_usd: float
    active_direct_loss_reduced_usd: float
    before_latent_paused_loss_usd: float
    after_latent_paused_loss_usd: float
    latent_paused_loss_delta_usd: float
    before_attribution_risk_usd: float
    after_attribution_risk_usd: float
    attribution_risk_reduced_usd: float
    before_active_compliance_flags: int
    after_active_compliance_flags: int
    before_field_mismatches: int
    after_field_mismatches: int


class LineClearanceStatus(BaseModel):
    line_id: str
    platform: str
    channel: str
    allocated_budget_usd: float
    stage2_gate_status: Literal["ready", "blocked"]
    post_patch_entity_status: str
    post_patch_mismatch_count: int
    clearance_verdict: Literal[
        "CLEARED_TO_LAUNCH",
        "STAGED_CLEAN_AWAITING_SIGN_OFF",
        "QUARANTINED_PAUSED",
        "BLOCKED_RESIDUAL_MISMATCH",
    ]
    notes: str


class Stage4RemediationReport(BaseModel):
    campaign_name: str
    client_name: str
    io_number: Optional[str] = None
    generated_at_utc: str
    plan_hash: str
    plan_hash_verified: bool
    integrity_notes: List[str] = Field(default_factory=list)
    stage2_decision: str
    approval_mode: Literal["human_approved", "non_interactive_staged"]
    approved_by: Optional[str] = None
    certificate_status: Literal[
        "CERTIFIED_FOR_LAUNCH",
        "CERTIFIED_FOR_PARTIAL_LAUNCH",
        "STAGED_PENDING_HUMAN_SIGN_OFF",
        "QUARANTINED_HOLD",
        "RESIDUAL_RISK_REMAINS",
    ]
    cleared_launch_budget_usd: float = 0.0
    quarantined_budget_usd: float = 0.0
    action_counts_by_class: Dict[str, int] = Field(default_factory=dict)
    exposure_delta: ExposureDeltaSummary
    line_clearances: List[LineClearanceStatus] = Field(default_factory=list)
    actions: List[RemediationAction] = Field(default_factory=list)