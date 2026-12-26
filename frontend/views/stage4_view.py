import json
from typing import Any, Dict
import pandas as pd
import streamlit as st

from frontend.api_client import PreflightAPIClient
from frontend.styles import status_badge_html


def render_stage4_view(
    client: PreflightAPIClient,
    campaign_id: str,
) -> None:
    st.subheader("Stage 4 · HITL Remediation Ledger & Dry-Run Launch Certification")

    if not st.session_state.get("stage3_report"):
        st.info("Run Stage 3 platform verification first to unlock Stage 4 remediation & launch certification.")
        return

    plan = st.session_state.get("stage1_plan") or {}
    s4_report = st.session_state.get("stage4_report")

    top_c1, top_c2 = st.columns([2.5, 1.2])
    with top_c1:
        st.caption(
            "Step 1 stages deterministic fixes and emergency quarantines in `non_interactive_staged` mode. "
            "Step 2 captures human trade-off decisions and row-level sign-off to issue the Launch Clearance Certificate."
        )
    with top_c2:
        if st.button(
            "🧪 Stage / Refresh Remediation Preview",
            use_container_width=True,
            type="secondary" if s4_report else "primary",
            key=f"s4_prev_btn_{campaign_id}",
        ):
            with st.spinner("Building 4-tier remediation ledger & running dry-run Stage 3 simulation..."):
                try:
                    st.session_state["stage4_report"] = client.preview_stage4(campaign_id)
                    st.toast("Stage 4 dry-run preview generated!", icon="🧪")
                    st.rerun()
                except Exception as exc:
                    st.error(str(exc))

    s4_report = st.session_state.get("stage4_report")
    if not s4_report:
        return

    st.divider()

    verdict = s4_report.get("certificate_status", "STAGED_PENDING_HUMAN_SIGN_OFF")
    hash_ok = s4_report.get("plan_hash_verified", False)
    signer = s4_report.get("approved_by") or "Pending Human Sign-Off"

    st.markdown(
        f"#### Launch Certificate Verdict: {status_badge_html(verdict)} &nbsp; "
        f"{status_badge_html('VERIFIED' if hash_ok else 'MISMATCH')} "
        f"<span style='font-size:0.88rem;opacity:0.8;'>Hash: <code>{s4_report.get('plan_hash')}</code> · "
        f"Reviewer: <code>{signer}</code></span>",
        unsafe_allow_html=True,
    )

    delta = s4_report.get("exposure_delta", {})
    d1, d2, d3, d4, d5 = st.columns(5)
    d1.metric(
        "Post-Patch Active Loss",
        f"${delta.get('after_active_direct_loss_usd', 0.0):,.2f}",
        delta=f"-${delta.get('active_direct_loss_reduced_usd', 0.0):,.2f} from ${delta.get('before_active_direct_loss_usd', 0.0):,.2f}",
        delta_color="normal",
    )
    d2.metric(
        "Post-Patch Attribution Risk",
        f"${delta.get('after_attribution_risk_usd', 0.0):,.2f}",
        delta=f"-${delta.get('attribution_risk_reduced_usd', 0.0):,.2f} from ${delta.get('before_attribution_risk_usd', 0.0):,.2f}",
        delta_color="normal",
    )
    d3.metric(
        "Post-Patch Latent (Paused)",
        f"${delta.get('after_latent_paused_loss_usd', 0.0):,.2f}",
        delta=f"{delta.get('latent_paused_loss_delta_usd', 0.0):+,.2f} vs pre-patch",
        delta_color="off",
    )
    d4.metric("Cleared Launch Budget", f"${s4_report.get('cleared_launch_budget_usd', 0.0):,.2f}")
    d5.metric("Quarantined / Held Budget", f"${s4_report.get('quarantined_budget_usd', 0.0):,.2f}")

    # Per-line launch clearance summary
    st.markdown("##### Per-Placement Launch Clearance Matrix")
    clearances = s4_report.get("line_clearances", [])
    if clearances:
        df_lc = pd.DataFrame(
            [
                {
                    "Line ID": lc["line_id"],
                    "Platform": f"{lc['platform']}:{lc['channel']}",
                    "Budget ($)": lc["allocated_budget_usd"],
                    "Stage 2 Gate": lc["stage2_gate_status"].upper(),
                    "Post-Patch State": lc["post_patch_entity_status"],
                    "Residual Mismatches": lc["post_patch_mismatch_count"],
                    "Clearance Verdict": lc["clearance_verdict"],
                    "Notes": lc["notes"],
                }
                for lc in clearances
            ]
        )
        st.dataframe(
            df_lc,
            use_container_width=True,
            hide_index=True,
            column_config={"Budget ($)": st.column_config.NumberColumn(format="$%.2f")},
        )

    # Interactive HITL Sign-Off & Action Tables
    actions = s4_report.get("actions", [])
    exec_actions = [a for a in actions if a["safety_class"] in {"PAUSE_IMMEDIATELY", "READY_FOR_PATCH"}]
    decide_actions = [a for a in actions if a["safety_class"] == "BLOCKED_ON_DECISION"]
    qa_actions = [a for a in actions if a["safety_class"] == "MANUAL_QA_CHECK"]

    t_signoff, t_decide, t_qa = st.tabs(
        [
            f"✅ Executable Quarantines & Patches ({len(exec_actions)})",
            f"⚖️ Escalated Human Trade-Offs ({len(decide_actions)})",
            f"📋 Manual Ad-Ops & Contractual QA ({len(qa_actions)})",
        ]
    )

    with t_signoff:
        budget_breach = not plan.get("budget_check_passed", True) and bool(plan.get("total_approved_budget_usd"))
        budget_choice = "defer"
        if budget_breach:
            st.markdown(
                f'<div class="callout-card callout-warn">'
                f"<strong>⚠️ IO Hard-Cap Trade-Off Detected:</strong> {plan.get('budget_check_note')}. "
                f"Choose how Stage 4 should handle line budgets during certification:"
                f"</div>",
                unsafe_allow_html=True,
            )
            budget_choice = st.radio(
                "Budget Cap Resolution Policy",
                options=["defer", "prorate"],
                format_func=lambda v: "1. Safe Hold — Keep entities PAUSED and defer budget split to client/planner"
                if v == "defer"
                else f"2. Pro-Rate — Scale line budgets proportionally to fit ${plan.get('total_approved_budget_usd', 0.0):,.2f} IO ceiling",
                key=f"s4_bchoice_{campaign_id}",
            )

        selected_action_ids = None
        if exec_actions:
            df_exec = pd.DataFrame(
                [
                    {
                        "Approve": a.get("approval_status") != "rejected",
                        "Action ID": a["action_id"],
                        "Safety Class": a["safety_class"],
                        "Platform": a["platform"],
                        "Entity": a["entity_path"],
                        "Field": a["target_field"],
                        "Current Value": a["current_platform_value"],
                        "Proposed Patch": a["proposed_patch_value"],
                        "Finding Risk ($)": a["finding_exposure_usd"],
                        "Rationale": a["rationale"],
                    }
                    for a in exec_actions
                ]
            )
            edited_exec = st.data_editor(
                df_exec,
                use_container_width=True,
                hide_index=True,
                disabled=[
                    "Action ID",
                    "Safety Class",
                    "Platform",
                    "Entity",
                    "Field",
                    "Current Value",
                    "Proposed Patch",
                    "Finding Risk ($)",
                    "Rationale",
                ],
                column_config={
                    "Finding Risk ($)": st.column_config.NumberColumn(format="$%.2f"),
                },
                key=f"s4_exec_editor_{campaign_id}",
            )
            selected_action_ids = edited_exec.loc[edited_exec["Approve"], "Action ID"].tolist()
        else:
            st.info("No executable patches or emergency pauses required.")

        sc1, sc2 = st.columns([2, 1.3])
        with sc1:
            reviewer_input = st.text_input(
                "Reviewer Name / Email (Required for Launch Certificate Sign-Off)",
                value=s4_report.get("approved_by") or "AdOps Reviewer",
                key=f"s4_reviewer_{campaign_id}",
            )
        with sc2:
            st.write("")
            cert_btn = st.button(
                "🛡️ Execute Dry-Run & Issue Launch Certificate",
                type="primary",
                use_container_width=True,
                disabled=not bool(reviewer_input.strip()),
                key=f"s4_cert_btn_{campaign_id}",
            )

        if cert_btn:
            with st.spinner("Applying HITL approvals, re-verifying snapshots via Stage 3, and issuing certificate..."):
                try:
                    certified = client.certify_stage4(
                        campaign_id=campaign_id,
                        approved_by=reviewer_input.strip(),
                        budget_resolution=budget_choice,
                        approved_action_ids=selected_action_ids,
                    )
                    st.session_state["stage4_report"] = certified
                    st.toast(f"Certificate Issued: {certified['certificate_status']}", icon="🛡️")
                    st.rerun()
                except Exception as exc:
                    st.error(str(exc))

    with t_decide:
        if not decide_actions:
            st.success("No escalated business trade-offs pending.")
        else:
            st.dataframe(
                pd.DataFrame(
                    [
                        {
                            "Action ID": a["action_id"],
                            "Entity": a["entity_path"],
                            "Field": a["target_field"],
                            "Current": a["current_platform_value"],
                            "Required Decision": a["proposed_patch_value"],
                            "Risk ($)": a["finding_exposure_usd"],
                            "Rationale": a["rationale"],
                        }
                        for a in decide_actions
                    ]
                ),
                use_container_width=True,
                hide_index=True,
                column_config={"Risk ($)": st.column_config.NumberColumn(format="$%.2f")},
            )

    with t_qa:
        if not qa_actions:
            st.info("No manual UI checks listed.")
        else:
            st.dataframe(
                pd.DataFrame(
                    [
                        {
                            "Action ID": a["action_id"],
                            "Scope": a["entity_path"],
                            "Control": a["target_field"],
                            "Verification Instruction": a["proposed_patch_value"],
                            "Rationale": a["rationale"],
                        }
                        for a in qa_actions
                    ]
                ),
                use_container_width=True,
                hide_index=True,
            )

    st.divider()
    dl1, dl2, dl3 = st.columns(3)
    csv_bytes = client.fetch_artifact_bytes(campaign_id, "stage4_remediation_ledger.csv")
    md_bytes = client.fetch_artifact_bytes(campaign_id, "stage4_launch_certificate.md")

    with dl1:
        if csv_bytes:
            st.download_button(
                "⬇️ Download Remediation Ledger (.csv)",
                data=csv_bytes,
                file_name=f"{campaign_id}_remediation_ledger.csv",
                mime="text/csv",
                use_container_width=True,
                key=f"s4_dl_csv_{campaign_id}",
            )
    with dl2:
        if md_bytes:
            st.download_button(
                "⬇️ Download Launch Certificate (.md)",
                data=md_bytes,
                file_name=f"{campaign_id}_launch_certificate.md",
                mime="text/markdown",
                use_container_width=True,
                key=f"s4_dl_md_{campaign_id}",
            )
    with dl3:
        st.download_button(
            "⬇️ Download Certificate Payload (.json)",
            data=json.dumps(s4_report, indent=2).encode("utf-8"),
            file_name=f"{campaign_id}_launch_certificate.json",
            mime="application/json",
            use_container_width=True,
            key=f"s4_dl_json_{campaign_id}",
        )