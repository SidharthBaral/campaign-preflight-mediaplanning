import hashlib
import json
import os
import re
import smtplib
import ssl
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import List, Optional, Tuple

import questionary
from dotenv import load_dotenv

SRC_DIR = Path(__file__).resolve().parents[2]
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from utils.schema import GateResult

load_dotenv()


def _clean_outbound_email(subject: str, body: str) -> Tuple[str, str]:
    """Removes internal pipeline banners and advisory tags before external client delivery."""
    clean_subj = re.sub(
        r"^\[ACTION REQUIRED\s*-\s*HUMAN APPROVAL PENDING\]\s*",
        "",
        subject,
    ).strip()
    clean_body = body.replace(" (Advisory)", "")
    clean_body = re.sub(r"(?m)^###\s+", "", clean_body)
    clean_body = clean_body.replace("*(Needed by ", "(Needed by ").replace(")*", ")")
    return clean_subj, clean_body


def _verify_plan_hash(plan_path: Path, expected_hash: str) -> bool:
    if not plan_path.exists():
        return False
    canonical_obj = json.loads(plan_path.read_text(encoding="utf-8"))
    canonical_str = json.dumps(canonical_obj, sort_keys=True, separators=(",", ":"))
    current_hash = hashlib.sha256(canonical_str.encode("utf-8")).hexdigest()[:12]
    return current_hash == expected_hash


def _edit_draft_in_system_editor(subject: str, body: str) -> Tuple[str, str]:
    """Opens Subject + Body in Notepad (Windows) or $EDITOR so the human can freely edit the email."""
    template = f"SUBJECT: {subject}\n---\n{body}\n"
    with tempfile.NamedTemporaryFile(
        mode="w+", suffix=".txt", delete=False, encoding="utf-8"
    ) as tmp:
        tmp.write(template)
        tmp_path = Path(tmp.name)

    default_editor = "notepad.exe" if sys.platform.startswith("win") else "nano"
    editor = os.getenv("EDITOR", default_editor)

    print(f"📝 Opening draft in {editor}... (Save and close the window when finished)")
    subprocess.run([editor, str(tmp_path)], check=True)

    edited_raw = tmp_path.read_text(encoding="utf-8")
    tmp_path.unlink(missing_ok=True)

    if "\n---\n" in edited_raw:
        subj_part, body_part = edited_raw.split("\n---\n", 1)
        new_subj = re.sub(r"^SUBJECT:\s*", "", subj_part.strip(), flags=re.IGNORECASE)
        return new_subj.strip(), body_part.strip()
    return subject, edited_raw.strip()


def _send_via_smtp(
    to_emails: List[str],
    cc_emails: List[str],
    subject: str,
    body: str,
) -> None:
    smtp_host = os.getenv("SMTP_HOST", "smtp.gmail.com")
    smtp_port = int(os.getenv("SMTP_PORT", "587"))
    smtp_user = os.getenv("SMTP_USER")
    smtp_password = os.getenv("SMTP_PASSWORD")
    sender_email = os.getenv("SENDER_EMAIL", smtp_user)

    if not smtp_user or not smtp_password or not sender_email:
        raise RuntimeError(
            "Missing SMTP credentials. Set SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASSWORD, "
            "and SENDER_EMAIL in your .env file."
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


def review_and_send_client_email(
    gap_report_path: str | Path,
    plan_json_path: str | Path,
    default_to: Optional[str] = None,
    default_cc: Optional[str] = None,
    dry_run: bool = False,
    audit_log_path: str | Path = "email_dispatch_log.json",
) -> bool:
    """Interactive HITL workflow to review, edit, approve, and send the Stage 2 client clarification email."""
    gate = GateResult.model_validate_json(Path(gap_report_path).read_text(encoding="utf-8"))

    open_client_asks = [
        f for f in gate.findings if f.status == "open" and f.audience == "client" and f.ask
    ]
    if not open_client_asks:
        print("✅ No open client questions/discrepancies in Stage 2 report; no email needed.")
        return False

    if not _verify_plan_hash(Path(plan_json_path), gate.plan_hash):
        raise ValueError(
            f"Plan hash mismatch! Stage 2 report ({gate.plan_hash}) is out of sync with '{plan_json_path}'. "
            "Re-run Stage 2 before sending client communications."
        )

    subject, body = _clean_outbound_email(gate.client_email_subject, gate.client_email_body)

    to_raw = questionary.text(
        "Client recipient email(s) (comma-separated):",
        default=default_to or "",
    ).ask()
    if not to_raw or not to_raw.strip():
        print("⏹️  No recipient entered. Email cancelled.")
        return False

    cc_raw = questionary.text(
        "CC email(s) (optional, comma-separated):",
        default=default_cc or "",
    ).ask() or ""

    reviewer = questionary.text(
        "Approver name/email (for audit log):",
        default="Account Manager",
    ).ask() or "Account Manager"

    to_list = [e.strip() for e in to_raw.split(",") if e.strip()]
    cc_list = [e.strip() for e in cc_raw.split(",") if e.strip()]

    while True:
        print("\n" + "=" * 72)
        print(f"TO      : {', '.join(to_list)}")
        if cc_list:
            print(f"CC      : {', '.join(cc_list)}")
        print(f"SUBJECT : {subject}")
        print("-" * 72)
        print(body)
        print("=" * 72 + "\n")

        action = questionary.select(
            "How would you like to proceed with this client email?",
            choices=[
                questionary.Choice("1. Approve & Send Email Now", value="send"),
                questionary.Choice("2. Edit Subject / Body in Editor", value="edit"),
                questionary.Choice("3. Cancel (Do Not Send)", value="cancel"),
            ],
        ).ask()

        if action == "edit":
            subject, body = _edit_draft_in_system_editor(subject, body)
            continue
        if action != "send":
            print("⏹️  Email dispatch cancelled by reviewer.")
            return False
        break

    if dry_run:
        print("🧪 [DRY-RUN] Email approved (SMTP send skipped in --dry-run mode).")
        dispatch_status = "dry_run_approved"
    else:
        _send_via_smtp(to_list, cc_list, subject, body)
        print(f"📨 Email sent to {', '.join(to_list)}!")
        dispatch_status = "sent"

    log_file = Path(audit_log_path)
    existing_logs = json.loads(log_file.read_text(encoding="utf-8")) if log_file.exists() else []
    existing_logs.append(
        {
            "campaign_name": gate.campaign_name,
            "io_number": gate.io_number,
            "plan_hash": gate.plan_hash,
            "status": dispatch_status,
            "approved_by": reviewer,
            "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "to": to_list,
            "cc": cc_list,
            "subject": subject,
            "body": body,
        }
    )
    log_file.write_text(json.dumps(existing_logs, indent=2), encoding="utf-8")
    return True