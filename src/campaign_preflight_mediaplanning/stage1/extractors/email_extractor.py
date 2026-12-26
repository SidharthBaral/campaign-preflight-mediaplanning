import html
import re
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import List, Optional
from utils.file_parser import parse_any_file
from utils.llm_interface import BaseLLM
from utils.schema import DocumentExtraction
from campaign_preflight_mediaplanning.stage1.cache import extract_with_cache

Q = r"(?:>\s*)*"
SPLIT_RE = r"\n(?=(?:>\s*)*-{3,}\s*Original Message\s*-{3,}|(?:>\s*)*From:\s*[^\n]+\n(?:>\s*)*(?:To|Date|Sent):)"


def _parse_email_timestamp(raw_header: str) -> Optional[str]:
    try:
        return parsedate_to_datetime(raw_header.strip()).replace(tzinfo=None).isoformat()
    except Exception:
        return None


def _escape_xml_tags(text: str) -> str:
    return (
        text.replace("</document>", "&lt;/document&gt;")
        .replace("</target_message>", "&lt;/target_message&gt;")
        .replace("</thread_history>", "&lt;/thread_history&gt;")
    )


def split_email_thread(raw_text: str) -> List[dict]:
    """Splits single- and multi-level (> >) quoted email threads into individual messages."""
    cleaned = re.split(r"\n-{10,}\nCONFIDENTIALITY NOTICE:", raw_text, maxsplit=1)[0].strip()
    parts = re.split(SPLIT_RE, cleaned)

    messages = []
    for idx, part in enumerate(parts):
        unquoted = "\n".join(re.sub(r"^(?:>\s?)+", "", ln) for ln in part.splitlines())
        unquoted = re.sub(r"^-{3,}\s*Original Message\s*-{3,}\s*", "", unquoted).strip()
        if not unquoted:
            continue

        from_m = re.search(r"^From:\s*(.+)$", unquoted, re.MULTILINE)
        date_m = re.search(r"^(?:Date|Sent):\s*(.+)$", unquoted, re.MULTILINE)

        sender = from_m.group(1).strip() if from_m else "unknown"
        msg_ts = _parse_email_timestamp(date_m.group(1)) if date_m else None
        older_context = "\n\n---\n\n".join(parts[idx + 1 :]) if idx + 1 < len(parts) else ""

        messages.append(
            {
                "index": idx,
                "sender": sender,
                "timestamp": msg_ts or "unknown",
                "body": unquoted,
                "history": older_context,
            }
        )
    return messages


def extract_email_file(
    file_path: Path, prompt_template: str, active_llm: BaseLLM
) -> List[DocumentExtraction]:
    print(f"✉️  Parsing Email Thread: {file_path.name}...")
    raw_text = parse_any_file(file_path)
    # Split BEFORE escaping so '> >' quote markers remain intact
    messages = split_email_thread(raw_text)

    results: List[DocumentExtraction] = []
    for msg in messages:
        msg_label = f"{file_path.name}#msg_{msg['index'] + 1}"
        safe_body = _escape_xml_tags(msg["body"])
        safe_history = _escape_xml_tags(msg["history"])

        xml_block = (
            f'<document name="{html.escape(msg_label)}" hint_type="email" '
            f'timestamp="{html.escape(msg["timestamp"])}" sender="{html.escape(msg["sender"])}">\n'
            f"<target_message>\n{safe_body}\n</target_message>\n"
            f"<thread_history>\n{safe_history}\n</thread_history>\n"
            f"</document>"
        )
        prompt = prompt_template.replace("{document_xml}", xml_block)

        # Cache key depends on message content/sender/timestamp—NOT msg_index
        fingerprint = f"{msg['sender']}|{msg['timestamp']}|{msg['body']}"
        print(f"🤖 Extracting message {msg['index'] + 1} from {file_path.name} ({msg['timestamp']})...")
        ext = extract_with_cache(fingerprint, prompt, msg_label, active_llm)
        ext.source_type = "email"
        if msg["timestamp"] != "unknown":
            ext.source_timestamp = msg["timestamp"]
        if msg["sender"] != "unknown":
            ext.sender_or_signatory = msg["sender"]
        results.append(ext)

    return results