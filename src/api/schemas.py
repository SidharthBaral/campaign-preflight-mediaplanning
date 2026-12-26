from typing import Dict, List, Literal, Optional
from pydantic import BaseModel, Field


class WorkspaceStatusResponse(BaseModel):
    campaign_id: str
    created_or_updated_utc: str
    input_documents: List[str] = Field(default_factory=list)
    platform_snapshots: List[str] = Field(default_factory=list)
    completed_stages: Dict[str, bool] = Field(default_factory=dict)
    available_artifacts: List[str] = Field(default_factory=list)


class Stage1RunRequest(BaseModel):
    authorized_signatories: Optional[List[str]] = Field(
        default=None,
        description="Optional allowlist of signatory emails. Leave null to auto-discover from the Signed IO.",
    )
    use_cache: bool = True


class Stage1ExtrasApprovalRequest(BaseModel):
    approved_proposed_keys: List[str] = Field(
        default_factory=list,
        description="List of proposed_key values from extra_discovered_items to approve into the plan.",
    )


class Stage2RunRequest(BaseModel):
    as_of_date: Optional[str] = Field(
        default=None,
        description="YYYY-MM-DD evaluation date (defaults to current system date when null).",
    )
    skip_llm: bool = False


class Stage2WaiverRequest(BaseModel):
    finding_ids: List[str] = Field(..., min_length=1)
    waived_by: str = Field(..., min_length=1, description="Reviewer name or email waiving the finding(s).")
    status: Literal["waived", "open"] = "waived"


class ClientEmailSendRequest(BaseModel):
    to_emails: List[str] = Field(..., min_length=1)
    cc_emails: List[str] = Field(default_factory=list)
    approved_by: str = Field(..., min_length=1)
    subject_override: Optional[str] = Field(
        default=None,
        description="Optional human-edited subject line. Uses cleaned Stage 2 draft subject when null.",
    )
    body_override: Optional[str] = Field(
        default=None,
        description="Optional human-edited email body. Uses cleaned Stage 2 draft body when null.",
    )
    dry_run: bool = Field(
        default=False,
        description="If true, validates plan_hash and logs approval without transmitting over SMTP.",
    )


class ClientEmailSendResponse(BaseModel):
    campaign_name: str
    io_number: Optional[str] = None
    plan_hash: str
    dispatch_status: Literal["sent", "dry_run_approved"]
    approved_by: str
    timestamp_utc: str
    to: List[str]
    cc: List[str]
    subject: str
    body: str


class Stage3RunRequest(BaseModel):
    verification_mode: Literal["pre_launch", "post_day_one_drift"] = "pre_launch"


class Stage4CertifyRequest(BaseModel):
    approved_by: str = Field(..., min_length=1, description="Human reviewer signing off on the launch certificate.")
    budget_resolution: Literal["defer", "prorate"] = Field(
        default="defer",
        description="'defer' keeps entities paused on IO hard-cap breaches; 'prorate' scales line budgets to fit the IO cap.",
    )
    approved_action_ids: Optional[List[str]] = Field(
        default=None,
        description="Action IDs to approve. When null, approves all executable PAUSE_IMMEDIATELY and READY_FOR_PATCH actions; when provided, unlisted executable actions are marked rejected.",
    )