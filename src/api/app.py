from collections import Counter
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import inspect
import json
import sys
from pathlib import Path
from typing import Annotated, List, Optional

from fastapi import Body, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

SRC_DIR = Path(__file__).resolve().parents[1]
PKG_DIR = SRC_DIR / "campaign_preflight_mediaplanning"
for p in (str(SRC_DIR), str(PKG_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from campaign_preflight_mediaplanning.stage1_ingest import ingest_campaign_packet
from campaign_preflight_mediaplanning.stage2.email_drafter import (
    build_client_email_and_internal_tasks,
)
from campaign_preflight_mediaplanning.stage2_gap_gate import run_stage2_gap_gate
from campaign_preflight_mediaplanning.stage3.comparators_and_exposure import (
    load_platform_config,
)
from campaign_preflight_mediaplanning.stage3.platform_parsers import (
    build_default_platform_registry,
)
from campaign_preflight_mediaplanning.stage3_verifier import verify_platform_setup
from campaign_preflight_mediaplanning.stage4 import (
    build_remediation_actions,
    render_certificate_markdown,
    run_dry_run_and_evaluate,
    write_ledger_csv,
)
from campaign_preflight_mediaplanning.stage4_remediation import run_stage4_remediation
from utils.schema import (
    CanonicalCampaignPlan,
    GateResult,
    PlatformSnapshot,
    Stage3VerificationReport,
    Stage4RemediationReport,
)

from .email_dispatch import clean_outbound_email, dispatch_approved_client_email
from .schemas import (
    ClientEmailSendRequest,
    ClientEmailSendResponse,
    Stage1ExtrasApprovalRequest,
    Stage1RunRequest,
    Stage2RunRequest,
    Stage2WaiverRequest,
    Stage3RunRequest,
    Stage4CertifyRequest,
    WorkspaceStatusResponse,
)
from .workspace import (
    WORKSPACES_ROOT,
    CampaignWorkspace,
    compute_canonical_plan_hash,
    create_or_get_workspace,
    list_all_workspaces,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    WORKSPACES_ROOT.mkdir(parents=True, exist_ok=True)
    yield


app = FastAPI(
    title="Campaign Preflight & Media-Planning Governance API",
    version="1.0.0",
    description=(
        "4-Stage automated campaign normalization, readiness gating, ad-server financial "
        "exposure verification, and HITL launch certification API."
    ),
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health", tags=["System"])
def health_check():
    return {"status": "ok", "workspaces_dir": str(WORKSPACES_ROOT.resolve())}


# ---------------------------------------------------------------------------
# Workspace & File Upload Endpoints
# ---------------------------------------------------------------------------


@app.get("/api/v1/campaigns", response_model=List[WorkspaceStatusResponse], tags=["Workspaces"])
def list_campaigns():
    return list_all_workspaces()


@app.post("/api/v1/campaigns", response_model=WorkspaceStatusResponse, tags=["Workspaces"])
def create_campaign_workspace(
    campaign_id: Annotated[Optional[str], Form()] = None,
    files: Annotated[Optional[List[UploadFile]], File()] = None,
):
    """Creates an isolated campaign workspace and optionally uploads initial IO/plan/email files."""
    ws = create_or_get_workspace(campaign_id)
    if files:
        ws.save_uploads(files, ws.inputs_dir)
    return ws.status()


@app.get(
    "/api/v1/campaigns/{campaign_id}",
    response_model=WorkspaceStatusResponse,
    tags=["Workspaces"],
)
def get_campaign_status(campaign_id: str):
    return CampaignWorkspace(campaign_id).status()


@app.post(
    "/api/v1/campaigns/{campaign_id}/documents",
    response_model=WorkspaceStatusResponse,
    tags=["Stage 1: Ingest & Merge"],
)
def upload_campaign_documents(
    campaign_id: str,
    files: Annotated[List[UploadFile], File(description="Signed IO PDFs, Media Plan XLSX, or Email TXT/EML files")],
):
    """Uploads or appends campaign documents (e.g., new client reply emails or Change Orders)."""
    ws = create_or_get_workspace(campaign_id)
    ws.save_uploads(files, ws.inputs_dir)
    return ws.status()


@app.post(
    "/api/v1/campaigns/{campaign_id}/snapshots",
    response_model=WorkspaceStatusResponse,
    tags=["Stage 3: Verification & Exposure"],
)
def upload_platform_snapshots(
    campaign_id: str,
    files: Annotated[List[UploadFile], File(description="Platform setup snapshot JSON or CSV exports")],
):
    """Uploads Google Ads, DV360, or Meta setup exports for Stage 3 & Stage 4."""
    ws = CampaignWorkspace(campaign_id)
    ws.require_exists()
    ws.save_uploads(files, ws.snapshots_dir)
    return ws.status()


# ---------------------------------------------------------------------------
# Stage 1: Document Normalization & Deterministic Merge
# ---------------------------------------------------------------------------


@app.post(
    "/api/v1/campaigns/{campaign_id}/stage1/run",
    response_model=CanonicalCampaignPlan,
    tags=["Stage 1: Ingest & Merge"],
)
def run_stage1(
    campaign_id: str,
    req: Annotated[Stage1RunRequest, Body()] = Stage1RunRequest(),
):
    ws = CampaignWorkspace(campaign_id)
    ws.require_exists()

    kwargs = {
        "input_dir": ws.inputs_dir,
        "output_path": ws.plan_path,
        "authorized_signatories": req.authorized_signatories,
        "interactive": False,
    }
    if "use_cache" in inspect.signature(ingest_campaign_packet).parameters:
        kwargs["use_cache"] = req.use_cache

    try:
        return ingest_campaign_packet(**kwargs)
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.patch(
    "/api/v1/campaigns/{campaign_id}/stage1/extras",
    response_model=CanonicalCampaignPlan,
    tags=["Stage 1: Ingest & Merge"],
)
def approve_stage1_extras(
    campaign_id: str,
    req: Stage1ExtrasApprovalRequest,
):
    """HTTP equivalent of Stage 1's interactive extra_discovered_items approval prompt."""
    ws = CampaignWorkspace(campaign_id)
    if not ws.plan_path.exists():
        raise HTTPException(status_code=404, detail="Stage 1 plan not found. Run /stage1/run first.")

    plan = CanonicalCampaignPlan.model_validate_json(ws.plan_path.read_text(encoding="utf-8"))
    approved_keys = set(req.approved_proposed_keys)

    for item in plan.extra_discovered_items:
        item.approved = item.proposed_key in approved_keys
        if (
            item.approved
            and "buffer" not in item.proposed_key.lower()
            and item.extracted_value not in plan.unverifiable_requirements
        ):
            plan.unverifiable_requirements.append(item.extracted_value)

    ws.plan_path.write_text(json.dumps(plan.model_dump(mode="json"), indent=2), encoding="utf-8")
    return plan


# ---------------------------------------------------------------------------
# Stage 2: Completeness & Launch Readiness Gate + HITL Email Dispatch
# ---------------------------------------------------------------------------


@app.post(
    "/api/v1/campaigns/{campaign_id}/stage2/run",
    response_model=GateResult,
    tags=["Stage 2: Readiness Gate"],
)
def run_stage2(
    campaign_id: str,
    req: Annotated[Stage2RunRequest, Body()] = Stage2RunRequest(),
):
    ws = CampaignWorkspace(campaign_id)
    if not ws.plan_path.exists():
        raise HTTPException(status_code=404, detail="Stage 1 output not found. Run Stage 1 first.")

    try:
        return run_stage2_gap_gate(
            plan_json_path=ws.plan_path,
            output_json_path=ws.gap_path,
            as_of_date=req.as_of_date,
            skip_llm=req.skip_llm,
        )
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.patch(
    "/api/v1/campaigns/{campaign_id}/stage2/waivers",
    response_model=GateResult,
    tags=["Stage 2: Readiness Gate"],
)
def update_stage2_waivers(
    campaign_id: str,
    req: Stage2WaiverRequest,
):
    """Applies human waivers (or re-opens findings) and recomputes line gating and client email draft."""
    ws = CampaignWorkspace(campaign_id)
    if not ws.plan_path.exists() or not ws.gap_path.exists():
        raise HTTPException(status_code=404, detail="Stage 1 or Stage 2 report missing.")

    plan = CanonicalCampaignPlan.model_validate_json(ws.plan_path.read_text(encoding="utf-8"))
    gate = GateResult.model_validate_json(ws.gap_path.read_text(encoding="utf-8"))

    target_ids = set(req.finding_ids)
    matched_any = False
    for f in gate.findings:
        if f.id in target_ids:
            matched_any = True
            f.status = req.status
            f.waived_by = req.waived_by if req.status == "waived" else None

    if not matched_any:
        raise HTTPException(status_code=404, detail=f"None of finding_ids {req.finding_ids} found in Stage 2 report.")

    blocked_line_set = {
        f.line_id
        for f in gate.findings
        if f.status == "open" and f.level == "blocker" and not f.advisory and f.line_id
    }
    campaign_level_blockers = [
        f
        for f in gate.findings
        if f.status == "open" and f.level == "blocker" and not f.advisory and f.line_id is None
    ]
    all_line_ids = [li.line_id for li in plan.line_items]

    if campaign_level_blockers:
        gate.blocked_lines = list(all_line_ids)
        gate.ready_lines = []
    else:
        gate.blocked_lines = [lid for lid in all_line_ids if lid in blocked_line_set]
        gate.ready_lines = [lid for lid in all_line_ids if lid not in blocked_line_set]

    open_warnings = [f for f in gate.findings if f.status == "open" and f.level == "warning"]
    if gate.blocked_lines and gate.ready_lines:
        gate.decision = "partial_hold"
    elif gate.blocked_lines or campaign_level_blockers:
        gate.decision = "hold"
    elif open_warnings:
        gate.decision = "pass_with_warnings"
    else:
        gate.decision = "pass"

    subj, body, tasks = build_client_email_and_internal_tasks(
        plan, gate.findings, gate.days_to_launch
    )
    gate.client_email_subject = subj
    gate.client_email_body = body
    gate.internal_tasks_by_owner = tasks

    ws.gap_path.write_text(json.dumps(gate.model_dump(mode="json"), indent=2), encoding="utf-8")
    return gate


@app.get(
    "/api/v1/campaigns/{campaign_id}/stage2/email/preview",
    tags=["Stage 2: Readiness Gate"],
)
def preview_client_email(campaign_id: str):
    """Returns the cleaned outbound client clarification email draft for UI display/editing."""
    ws = CampaignWorkspace(campaign_id)
    if not ws.gap_path.exists():
        raise HTTPException(status_code=404, detail="Stage 2 report not found.")

    gate = GateResult.model_validate_json(ws.gap_path.read_text(encoding="utf-8"))
    clean_subj, clean_body = clean_outbound_email(
        gate.client_email_subject, gate.client_email_body
    )
    return {
        "campaign_name": gate.campaign_name,
        "io_number": gate.io_number,
        "plan_hash": gate.plan_hash,
        "approval_banner": gate.email_approval_banner,
        "subject": clean_subj,
        "body": clean_body,
    }


@app.post(
    "/api/v1/campaigns/{campaign_id}/stage2/email/send",
    response_model=ClientEmailSendResponse,
    tags=["Stage 2: Readiness Gate"],
)
def send_client_email(campaign_id: str, req: ClientEmailSendRequest):
    """Sends (or dry-run logs) the human-approved/edited client clarification email."""
    ws = CampaignWorkspace(campaign_id)
    ws.require_exists()
    return dispatch_approved_client_email(ws, req)


# ---------------------------------------------------------------------------
# Stage 3: Ad-Server Verification & Financial Exposure Engine
# ---------------------------------------------------------------------------


@app.post(
    "/api/v1/campaigns/{campaign_id}/stage3/run",
    response_model=Stage3VerificationReport,
    tags=["Stage 3: Verification & Exposure"],
)
def run_stage3(
    campaign_id: str,
    req: Annotated[Stage3RunRequest, Body()] = Stage3RunRequest(),
):
    ws = CampaignWorkspace(campaign_id)
    if not ws.plan_path.exists() or not ws.gap_path.exists():
        raise HTTPException(
            status_code=400,
            detail="Run Stage 1 and Stage 2 before executing Stage 3 verification.",
        )

    sources = ws.load_snapshot_sources()
    return verify_platform_setup(
        unified_plan_path=ws.plan_path,
        gap_report_path=ws.gap_path,
        platform_sources=sources,
        output_dir=ws.outputs_dir,
        prefix="stage3",
        verification_mode=req.verification_mode,
    )


# ---------------------------------------------------------------------------
# Stage 4: HITL Remediation Ledger & Dry-Run Launch Certification
# ---------------------------------------------------------------------------


@app.post(
    "/api/v1/campaigns/{campaign_id}/stage4/preview",
    response_model=Stage4RemediationReport,
    tags=["Stage 4: Remediation & Certification"],
)
def preview_stage4_remediation(campaign_id: str):
    """
    Step 1 of Stage 4 HITL: Generates the 4-tier safety-classified ledger and dry-run exposure delta
    in 'non_interactive_staged' mode without claiming human sign-off.
    """
    ws = CampaignWorkspace(campaign_id)
    if not (ws.plan_path.exists() and ws.gap_path.exists() and ws.stage3_json_path.exists()):
        raise HTTPException(
            status_code=400,
            detail="Stages 1, 2, and 3 outputs must exist before running Stage 4.",
        )

    sources = ws.load_snapshot_sources()
    return run_stage4_remediation(
        unified_plan_path=ws.plan_path,
        gap_report_path=ws.gap_path,
        stage3_report_path=ws.stage3_json_path,
        platform_sources=sources,
        output_dir=ws.outputs_dir,
        prefix="stage4",
        interactive=False,
        approved_by=None,
    )


@app.post(
    "/api/v1/campaigns/{campaign_id}/stage4/certify",
    response_model=Stage4RemediationReport,
    tags=["Stage 4: Remediation & Certification"],
)
def certify_stage4_launch(campaign_id: str, req: Stage4CertifyRequest):
    """
    Step 2 of Stage 4 HITL: Applies human budget trade-off decisions ('defer' vs. 'prorate')
    and per-action approval selections, executes dry-run re-verification, and issues the Launch Certificate.
    """
    ws = CampaignWorkspace(campaign_id)
    if not (ws.plan_path.exists() and ws.gap_path.exists() and ws.stage3_json_path.exists()):
        raise HTTPException(
            status_code=400,
            detail="Stages 1, 2, and 3 outputs must exist before certifying Stage 4.",
        )

    plan = CanonicalCampaignPlan.model_validate_json(ws.plan_path.read_text(encoding="utf-8"))
    gap_data = json.loads(ws.gap_path.read_text(encoding="utf-8"))
    stage3_before = Stage3VerificationReport.model_validate_json(
        ws.stage3_json_path.read_text(encoding="utf-8")
    )

    computed_hash = compute_canonical_plan_hash(ws.plan_path)
    s2_hash = gap_data.get("plan_hash")
    s3_hash = stage3_before.plan_hash
    integrity_notes: List[str] = []
    hash_ok = True
    if s2_hash and s2_hash != computed_hash:
        hash_ok = False
        integrity_notes.append(f"Stage 2 plan_hash ({s2_hash}) differs from Stage 1 plan ({computed_hash}).")
    if s3_hash and s3_hash != computed_hash:
        hash_ok = False
        integrity_notes.append(f"Stage 3 plan_hash ({s3_hash}) differs from Stage 1 plan ({computed_hash}).")

    cfg = load_platform_config(None)
    platform_caps = cfg.get("platforms", {})
    registry = build_default_platform_registry()
    snapshots: List[PlatformSnapshot] = [
        registry.parse_snapshot(src) for src in ws.load_snapshot_sources()
    ]

    actions = build_remediation_actions(plan, gap_data, stage3_before, snapshots, platform_caps)
    working_plan = plan.model_copy(deep=True)
    reviewer = req.approved_by.strip()

    # Apply HITL budget ceiling trade-off if requested
    if (
        req.budget_resolution == "prorate"
        and not working_plan.budget_check_passed
        and working_plan.total_approved_budget_usd
    ):
        cap = working_plan.total_approved_budget_usd
        cur_sum = sum(li.allocated_budget_usd or 0.0 for li in working_plan.line_items)
        if cur_sum > 0:
            scale = cap / cur_sum
            running = 0.0
            for idx, li in enumerate(working_plan.line_items):
                if idx < len(working_plan.line_items) - 1:
                    new_b = round((li.allocated_budget_usd or 0.0) * scale, 2)
                    running += new_b
                else:
                    new_b = round(cap - running, 2)
                li.allocated_budget_usd = new_b
            working_plan.budget_check_passed = True
            working_plan.budget_check_note = f"HITL pro-rated to IO cap ${cap:,.2f} by {reviewer}"

            new_budgets = {li.line_id: li.allocated_budget_usd for li in working_plan.line_items}
            for act in actions:
                if act.target_field == "allocated_budget_usd" and act.line_id in new_budgets:
                    b_val = float(new_budgets[act.line_id] or 0.0)
                    act.safety_class = "READY_FOR_PATCH"
                    act.proposed_patch_value = f"${b_val:,.2f}"
                    act.patch_payload = b_val
                    act.approval_status = "staged_pending_human"
                    act.rationale = (
                        f"HITL pro-rated budget approved by {reviewer} to fit ${cap:,.2f} IO ceiling."
                    )
                elif act.target_field == "total_approved_budget_usd":
                    act.approval_status = "approved"
                    act.approved_by = reviewer
                    act.proposed_patch_value = f"RESOLVED_VIA_PRORATE (${cap:,.2f})"

    # Apply row-level human sign-off / rejection on executable actions
    selected_ids = set(req.approved_action_ids) if req.approved_action_ids is not None else None
    for act in actions:
        if act.safety_class in {"PAUSE_IMMEDIATELY", "READY_FOR_PATCH"}:
            if selected_ids is None or act.action_id in selected_ids:
                act.approval_status = "approved"
                act.approved_by = reviewer
            else:
                act.approval_status = "rejected"
                act.approved_by = reviewer

    delta, line_clearances, cert_status, cleared_budget, quarantined_budget = run_dry_run_and_evaluate(
        working_plan=working_plan,
        gap_file=ws.gap_path,
        gap_data=gap_data,
        stage3_before=stage3_before,
        snapshots=snapshots,
        actions=actions,
        approval_mode="human_approved",
        hash_ok=hash_ok,
        config_path=None,
        registry=registry,
    )

    report = Stage4RemediationReport(
        campaign_name=working_plan.campaign_name,
        client_name=working_plan.client_name,
        io_number=working_plan.io_number,
        generated_at_utc=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        plan_hash=computed_hash,
        plan_hash_verified=hash_ok,
        integrity_notes=integrity_notes,
        stage2_decision=str(gap_data.get("decision", "hold")).lower(),
        approval_mode="human_approved",
        approved_by=reviewer,
        certificate_status=cert_status,  # type: ignore[arg-type]
        cleared_launch_budget_usd=cleared_budget,
        quarantined_budget_usd=quarantined_budget,
        action_counts_by_class=dict(Counter(a.safety_class for a in actions)),
        exposure_delta=delta,
        line_clearances=line_clearances,
        actions=actions,
    )

    csv_out = ws.outputs_dir / "stage4_remediation_ledger.csv"
    json_out = ws.outputs_dir / "stage4_launch_certificate.json"
    md_out = ws.outputs_dir / "stage4_launch_certificate.md"

    write_ledger_csv(csv_out, actions)
    json_out.write_text(json.dumps(report.model_dump(mode="json"), indent=2), encoding="utf-8")
    md_out.write_text(render_certificate_markdown(report), encoding="utf-8")
    return report


# ---------------------------------------------------------------------------
# Artifact Download Endpoint (CSV Ledger, Markdown Reports, JSON Contracts)
# ---------------------------------------------------------------------------


@app.get("/api/v1/campaigns/{campaign_id}/artifacts/{filename}", tags=["Artifacts"])
def download_artifact(campaign_id: str, filename: str):
    ws = CampaignWorkspace(campaign_id)
    ws.require_exists()

    safe_name = Path(filename).name
    target = (ws.outputs_dir / safe_name).resolve()
    if ws.outputs_dir.resolve() not in target.parents or not target.is_file():
        raise HTTPException(status_code=404, detail=f"Artifact '{safe_name}' not found.")

    return FileResponse(path=target, filename=safe_name)