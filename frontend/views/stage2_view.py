from datetime import date
from typing import Any, Dict
import pandas as pd
import streamlit as st

from frontend.api_client import PreflightAPIClient
from frontend.styles import status_badge_html


def render_stage2_view(
    client: PreflightAPIClient,
    campaign_id: str,
) -> None:
    st.subheader("Stage 2 · Completeness & Launch Readiness Gate")

    if not st.session_state.get("stage1_plan"):
        st.info("Run Stage 1 first to generate `unified_campaign_plan.json`.")
        return

    c1, c2, c3, c4 = st.columns([1.4, 1.2, 1.2, 1.2])
    with c1:
        pin_date = st.checkbox("Pin Custom Evaluation Date (`as_of_date`)", value=True, key=f"s2_pin_{campaign_id}")
    with c2:
        eval_dt = st.date_input(
            "Evaluation Date",
            value=date(2026, 12, 11),
            disabled=not pin_date,
            key=f"s2_dt_{campaign_id}",
        )
    with c3:
        skip_llm = st.toggle("Deterministic Rules Only", value=False, key=f"s2_skipllm_{campaign_id}")
    with c4:
        st.write("")
        run_s2 = st.button(
            "🚦 Run Readiness Gate",
            type="primary",
            use_container_width=True,
            key=f"s2_run_{campaign_id}",
        )

    if run_s2:
        as_of_str = eval_dt.isoformat() if pin_date else None
        with st.spinner("Evaluating deterministic launch rules & free-text ambiguity audit..."):
            try:
                gate = client.run_stage2(campaign_id, as_of_date=as_of_str, skip_llm=skip_llm)
                st.session_state["stage2_gate"] = gate
                st.session_state.pop(f"email_preview_{campaign_id}", None)
                st.toast(f"Stage 2 Gate Verdict: {gate['decision'].upper()}", icon="🚦")
                st.rerun()
            except Exception as exc:
                st.error(str(exc))

    gate = st.session_state.get("stage2_gate")
    if not gate:
        return

    st.divider()

    decision = gate.get("decision", "hold")
    ready_lines = gate.get("ready_lines", [])
    blocked_lines = gate.get("blocked_lines", [])
    findings = gate.get("findings", [])
    open_blockers = [f for f in findings if f["status"] == "open" and f["level"] == "blocker"]
    open_warnings = [f for f in findings if f["status"] == "open" and f["level"] == "warning"]

    st.markdown(
        f"#### Gate Verdict: {status_badge_html(decision)} &nbsp; "
        f"<span style='font-size:0.88rem;opacity:0.78;'>Plan Hash: <code>{gate.get('plan_hash')}</code> · "
        f"As of: <code>{gate.get('as_of_date')}</code></span>",
        unsafe_allow_html=True,
    )

    k1, k2, k3, k4 = st.columns(4)
    k1.metric("Days to Launch", f"{gate.get('days_to_launch')} d" if gate.get("days_to_launch") is not None else "N/A")
    k2.metric("Open Launch Blockers", len(open_blockers))
    k3.metric("Ready Placements", len(ready_lines), delta=", ".join(ready_lines) if ready_lines else "None")
    k4.metric(
        "Blocked Placements",
        len(blocked_lines),
        delta=", ".join(blocked_lines) if blocked_lines else "None",
        delta_color="inverse" if blocked_lines else "normal",
    )

    if gate.get("newly_resolved_ids"):
        st.success("Newly Resolved Since Prior Run: " + ", ".join(gate["newly_resolved_ids"]))

    tab_findings, tab_tasks, tab_email = st.tabs(
        [
            f"🔍 Audit Findings & Waivers ({len(findings)})",
            "🗂️ Internal Agency Tasks by Owner",
            "✉️ HITL Client Clarification Email Studio",
        ]
    )

    with tab_findings:
        df_f = pd.DataFrame(
            [
                {
                    "Waive": f["status"] == "waived",
                    "Status": f["status"].upper(),
                    "Level": f["level"].upper(),
                    "Layer": "LLM (Advisory)" if f.get("advisory") else "Rule",
                    "Line": f.get("line_id") or "CAMPAIGN",
                    "Owner": f.get("owner", ""),
                    "Due": f.get("needed_by") or "—",
                    "Why / Risk": f["why"],
                    "Client Ask": f.get("ask") or "—",
                    "Finding ID": f["id"],
                }
                for f in findings
            ]
        )
        edited_f = st.data_editor(
            df_f,
            use_container_width=True,
            hide_index=True,
            disabled=["Status", "Level", "Layer", "Line", "Owner", "Due", "Why / Risk", "Client Ask", "Finding ID"],
            key=f"s2_waiver_table_{campaign_id}",
        )

        w_col1, w_col2 = st.columns([2, 1])
        with w_col1:
            waiver_reviewer = st.text_input(
                "Reviewer Name / Email for Waiver Audit Trail",
                value="Account Lead",
                key=f"s2_waiver_user_{campaign_id}",
            )
        with w_col2:
            st.write("")
            if st.button("💾 Apply Waiver Changes", use_container_width=True, key=f"s2_apply_waiver_{campaign_id}"):
                orig_waived = {f["id"] for f in findings if f["status"] == "waived"}
                new_waived = set(edited_f.loc[edited_f["Waive"], "Finding ID"].tolist())
                to_waive = sorted(new_waived - orig_waived)
                to_reopen = sorted(orig_waived - new_waived)

                try:
                    updated_gate = gate
                    if to_waive:
                        updated_gate = client.update_stage2_waivers(
                            campaign_id, to_waive, waived_by=waiver_reviewer, status="waived"
                        )
                    if to_reopen:
                        updated_gate = client.update_stage2_waivers(
                            campaign_id, to_reopen, waived_by=waiver_reviewer, status="open"
                        )
                    st.session_state["stage2_gate"] = updated_gate
                    st.session_state.pop(f"email_preview_{campaign_id}", None)
                    st.toast("Updated waivers and recomputed readiness gate!", icon="✅")
                    st.rerun()
                except Exception as exc:
                    st.error(str(exc))

    with tab_tasks:
        tasks_by_owner = gate.get("internal_tasks_by_owner", {})
        if not tasks_by_owner:
            st.success("No open internal tasks.")
        else:
            owner_cols = st.columns(len(tasks_by_owner))
            for col, (owner, items) in zip(owner_cols, tasks_by_owner.items()):
                with col:
                    st.markdown(f"##### 👤 {owner} ({len(items)})")
                    for item in items:
                        st.markdown(f"- {item}")

    with tab_email:
        st.markdown(
            f'<div class="callout-card callout-warn">'
            f"<strong>Human Approval Guardrail:</strong> <code>{gate.get('email_approval_banner')}</code> — "
            f"Review or edit the consolidated client questions below before dispatching."
            f"</div>",
            unsafe_allow_html=True,
        )

        preview_key = f"email_preview_{campaign_id}"
        if preview_key not in st.session_state:
            try:
                st.session_state[preview_key] = client.preview_client_email(campaign_id)
            except Exception:
                st.session_state[preview_key] = {
                    "subject": gate.get("client_email_subject", ""),
                    "body": gate.get("client_email_body", ""),
                }

        preview = st.session_state[preview_key]
        e_col1, e_col2, e_col3 = st.columns([1.6, 1.4, 1.2])
        with e_col1:
            to_str = st.text_input(
                "To (Client Recipient Email(s), comma-separated)",
                placeholder="client.contact@brand.com",
                key=f"s2_to_{campaign_id}",
            )
        with e_col2:
            cc_str = st.text_input(
                "CC (optional, comma-separated)",
                placeholder="planner@agency.com",
                key=f"s2_cc_{campaign_id}",
            )
        with e_col3:
            approver_str = st.text_input(
                "Approved By",
                value="Account Manager",
                key=f"s2_email_approver_{campaign_id}",
            )

        subj_edit = st.text_input(
            "Email Subject",
            value=preview.get("subject", ""),
            key=f"s2_subj_{campaign_id}_{gate.get('plan_hash')}",
        )
        body_edit = st.text_area(
            "Email Body (Editable)",
            value=preview.get("body", ""),
            height=290,
            key=f"s2_body_{campaign_id}_{gate.get('plan_hash')}",
        )

        act_c1, act_c2 = st.columns([1.5, 1.5])
        with act_c1:
            dry_run_mode = st.toggle(
                "Dry-Run Approval Mode (log sign-off without live SMTP transmission)",
                value=True,
                key=f"s2_email_dry_{campaign_id}",
            )
        with act_c2:
            send_btn = st.button(
                "📨 Approve & Dispatch Client Email",
                type="primary",
                use_container_width=True,
                disabled=not bool(to_str.strip()),
                key=f"s2_send_btn_{campaign_id}",
            )

        if send_btn:
            to_list = [x.strip() for x in to_str.split(",") if x.strip()]
            cc_list = [x.strip() for x in cc_str.split(",") if x.strip()]
            with st.spinner("Verifying plan_hash & dispatching email..."):
                try:
                    res = client.send_client_email(
                        campaign_id=campaign_id,
                        to_emails=to_list,
                        cc_emails=cc_list,
                        approved_by=approver_str,
                        subject_override=subj_edit,
                        body_override=body_edit,
                        dry_run=dry_run_mode,
                    )
                    st.success(
                        f"Email `{res['dispatch_status']}` recorded at {res['timestamp_utc']} "
                        f"(Plan Hash `{res['plan_hash']}` verified)."
                    )
                except Exception as exc:
                    st.error(str(exc))