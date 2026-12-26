import json
import os
import re
import smtplib
import ssl
import sys
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import List, Tuple

from dotenv import load_dotenv
from fastapi import HTTPException

SRC_DIR = Path(__file__).resolve().parents[1]
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from utils.schema import GateResult
from .schemas import ClientEmailSendRequest, ClientEmailSendResponse
from .workspace import CampaignWorkspace, compute_canonical_plan_hash

load_dotenv()


def clean_outbound_email(subject: str, body: str) -> Tuple[str, str]:
    clean_subj = re.sub(
        r"^\[ACTION REQUIRED\s*-\s*HUMAN APPROVAL PENDING\]\s*",
        "",
        subject,
    ).strip()
    clean_body = body.replace(" (Advisory)", "")
    clean_body = re.sub(r"(?m)^###\s+", "", clean_body)
    clean_body = clean_body.replace("*(Needed by ", "(Needed by ").replace(")*", ")")
    return clean_subj, clean_body


def _send_smtp(to_emails: List[str], cc_emails: List[str], subject: str, body: str) -> None:
    smtp_host = os.getenv("SMTP_HOST", "smtp.gmail.com")
    smtp_port = int(os.getenv("SMTP_PORT", "587"))
    smtp_user = os.getenv("SMTP_USER")
    smtp_password = os.getenv("SMTP_PASSWORD")
    sender_email = os.getenv("SENDER_EMAIL", smtp_user)

    if not smtp_user or not smtp_password or not sender_email:
        raise HTTPException(
            status_code=500,
            detail=(
                "Missing SMTP configuration. Set SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASSWORD, "
                "and SENDER_EMAIL in .env (or set dry_run=true to test approval logging)."
            ),
        )

    msg = EmailMessage()
    msg["From"] = sender_email
    msg["To"] = ", ".join(to_emails)
    if cc_emails:
        msg["Cc"] = ", ".join(cc_emails)
    msg["Subject"] = subject
    msg.set_content(body)

    context = ssl.create_default_context()
    with smtplib.SMTP(smtp_host, smtp_port, timeout=30) as server:
        server.ehlo()
        server.starttls(context=context)
        server.ehlo()
        server.login(smtp_user, smtp_password)
        server.send_message(msg)


def dispatch_approved_client_email(
    ws: CampaignWorkspace,
    req: ClientEmailSendRequest,
) -> ClientEmailSendResponse:
    if not ws.plan_path.exists() or not ws.gap_path.exists():
        raise HTTPException(
            status_code=400,
            detail="Both Stage 1 and Stage 2 must be executed before sending a client email.",
        )

    gate = GateResult.model_validate_json(ws.gap_path.read_text(encoding="utf-8"))
    live_hash = compute_canonical_plan_hash(ws.plan_path)
    if gate.plan_hash != live_hash:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Plan hash mismatch: Stage 2 report ({gate.plan_hash}) is stale relative to "
                f"Stage 1 plan ({live_hash}). Re-run Stage 2 before sending client email."
            ),
        )

    default_subj, default_body = clean_outbound_email(
        gate.client_email_subject, gate.client_email_body
    )
    final_subject = (req.subject_override or default_subj).strip()
    final_body = (req.body_override or default_body).strip()

    if req.dry_run:
        status_val = "dry_run_approved"
    else:
        _send_smtp(req.to_emails, req.cc_emails, final_subject, final_body)
        status_val = "sent"

    now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    record = ClientEmailSendResponse(
        campaign_name=gate.campaign_name,
        io_number=gate.io_number,
        plan_hash=gate.plan_hash,
        dispatch_status=status_val,  # type: ignore[arg-type]
        approved_by=req.approved_by,
        timestamp_utc=now_utc,
        to=req.to_emails,
        cc=req.cc_emails,
        subject=final_subject,
        body=final_body,
    )

    existing = (
        json.loads(ws.email_log_path.read_text(encoding="utf-8"))
        if ws.email_log_path.exists()
        else []
    )
    existing.append(record.model_dump(mode="json"))
    ws.email_log_path.write_text(json.dumps(existing, indent=2), encoding="utf-8")
    return record