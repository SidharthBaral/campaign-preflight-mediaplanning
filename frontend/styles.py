from typing import Dict
import streamlit as st


def inject_custom_css() -> None:
    st.markdown(
        """
        <style>
        .block-container {
            padding-top: 1.4rem;
            padding-bottom: 2.5rem;
            max-width: 1420px;
        }
        .hero-banner {
            padding: 1.15rem 1.5rem;
            border-radius: 14px;
            background: linear-gradient(135deg, rgba(30, 64, 175, 0.16), rgba(15, 118, 110, 0.14));
            border: 1px solid rgba(99, 102, 241, 0.28);
            margin-bottom: 1rem;
        }
        .hero-title {
            font-size: 1.55rem;
            font-weight: 700;
            margin: 0;
            letter-spacing: -0.01em;
        }
        .hero-sub {
            font-size: 0.92rem;
            opacity: 0.82;
            margin-top: 0.25rem;
        }
        .stepper-grid {
            display: grid;
            grid-template-columns: repeat(4, 1fr);
            gap: 0.75rem;
            margin-bottom: 1.15rem;
        }
        .step-card {
            padding: 0.75rem 1rem;
            border-radius: 11px;
            border: 1px solid rgba(148, 163, 184, 0.25);
            background: rgba(148, 163, 184, 0.06);
        }
        .step-card.done {
            border-color: rgba(16, 185, 129, 0.48);
            background: rgba(16, 185, 129, 0.10);
        }
        .step-label {
            font-size: 0.76rem;
            text-transform: uppercase;
            letter-spacing: 0.05em;
            opacity: 0.75;
            font-weight: 600;
        }
        .step-name {
            font-size: 0.95rem;
            font-weight: 700;
            margin-top: 0.15rem;
        }
        .badge {
            display: inline-block;
            padding: 0.22rem 0.68rem;
            border-radius: 999px;
            font-size: 0.78rem;
            font-weight: 700;
            letter-spacing: 0.03em;
        }
        .badge-green {
            background: rgba(16, 185, 129, 0.18);
            color: #10b981;
            border: 1px solid rgba(16, 185, 129, 0.4);
        }
        .badge-amber {
            background: rgba(245, 158, 11, 0.18);
            color: #f59e0b;
            border: 1px solid rgba(245, 158, 11, 0.4);
        }
        .badge-red {
            background: rgba(239, 68, 68, 0.18);
            color: #ef4444;
            border: 1px solid rgba(239, 68, 68, 0.4);
        }
        .badge-blue {
            background: rgba(59, 130, 246, 0.18);
            color: #3b82f6;
            border: 1px solid rgba(59, 130, 246, 0.4);
        }
        .callout-card {
            padding: 0.9rem 1.15rem;
            border-radius: 10px;
            border-left: 4px solid #3b82f6;
            background: rgba(59, 130, 246, 0.08);
            margin-bottom: 0.9rem;
        }
        .callout-danger {
            border-left-color: #ef4444;
            background: rgba(239, 68, 68, 0.09);
        }
        .callout-success {
            border-left-color: #10b981;
            background: rgba(16, 185, 129, 0.09);
        }
        .callout-warn {
            border-left-color: #f59e0b;
            background: rgba(245, 158, 11, 0.09);
        }
        </style>
        """,
        unsafe_allow_html=True,
    )


def status_badge_html(label: str) -> str:
    up = (label or "").upper()
    if up in {"PASS", "CERTIFIED_FOR_LAUNCH", "CLEARED_TO_LAUNCH", "OK", "VERIFIED"}:
        cls = "badge-green"
    elif up in {
        "PARTIAL_HOLD",
        "PASS_WITH_WARNINGS",
        "CERTIFIED_FOR_PARTIAL_LAUNCH",
        "STAGED_PENDING_HUMAN_SIGN_OFF",
        "STAGED_CLEAN_AWAITING_SIGN_OFF",
    }:
        cls = "badge-amber"
    elif up in {"HOLD", "QUARANTINED_HOLD", "RESIDUAL_RISK_REMAINS", "MISMATCH", "BLOCKED"}:
        cls = "badge-red"
    else:
        cls = "badge-blue"
    return f'<span class="badge {cls}">{up}</span>'


def render_pipeline_stepper(completed: Dict[str, bool], campaign_id: str) -> None:
    steps = [
        ("Stage 1", "Ingest & Contract Merge", completed.get("stage1_plan", False)),
        ("Stage 2", "Readiness & Gap Gate", completed.get("stage2_gate", False)),
        ("Stage 3", "Ad-Server Exposure Audit", completed.get("stage3_verification", False)),
        ("Stage 4", "HITL Remediation & Cert", completed.get("stage4_certification", False)),
    ]
    cards_html = []
    for code, title, is_done in steps:
        cls = "step-card done" if is_done else "step-card"
        icon = "✅" if is_done else "⏳"
        cards_html.append(
            f'<div class="{cls}">'
            f'<div class="step-label">{icon} {code} · {campaign_id}</div>'
            f'<div class="step-name">{title}</div>'
            f"</div>"
        )
    st.markdown(
        f'<div class="stepper-grid">{"".join(cards_html)}</div>',
        unsafe_allow_html=True,
    )