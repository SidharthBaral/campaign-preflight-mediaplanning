from typing import Any, Dict
import pandas as pd
import streamlit as st

from frontend.api_client import PreflightAPIClient
from frontend.styles import status_badge_html


def render_stage1_view(
    client: PreflightAPIClient,
    campaign_id: str,
    ws_status: Dict[str, Any],
) -> None:
    st.subheader("Stage 1 · Multi-Document Normalization & Deterministic Merge")

    with st.expander(
        f"📂 Campaign Packet Documents ({len(ws_status.get('input_documents', []))} uploaded)",
        expanded=not bool(ws_status.get("input_documents")),
    ):
        existing_docs = ws_status.get("input_documents", [])
        if existing_docs:
            st.caption("Uploaded files: " + " · ".join(f"`{d}`" for d in existing_docs))
        else:
            st.info("Upload a Signed IO (`.pdf`), Media Plan (`.xlsx`/`.csv`), and Email threads (`.txt`/`.eml`).")

        new_docs = st.file_uploader(
            "Add or update campaign documents (client replies, Change Orders, plans, IOs)",
            type=["pdf", "xlsx", "xls", "csv", "txt", "md", "eml", "docx"],
            accept_multiple_files=True,
            key=f"s1_uploader_{campaign_id}",
        )
        if new_docs and st.button("⬆️ Upload Documents to Workspace", key=f"s1_up_btn_{campaign_id}"):
            with st.spinner("Uploading files..."):
                client.upload_documents(campaign_id, new_docs)
                st.toast("Documents uploaded!", icon="✅")
                st.rerun()

    col_a, col_b, col_c = st.columns([2.2, 1, 1.2])
    with col_a:
        sig_raw = st.text_input(
            "Authorized Signatory Emails (optional, comma-separated — leave blank to auto-discover from Signed IO)",
            placeholder="e.g., priya.nair@zenithfoods.example",
            key=f"s1_sig_{campaign_id}",
        )
    with col_b:
        use_cache = st.toggle("Use Extraction Cache", value=True, key=f"s1_cache_{campaign_id}")
    with col_c:
        st.write("")
        run_clicked = st.button(
            "🚀 Run Stage 1 Merge",
            type="primary",
            use_container_width=True,
            disabled=not bool(ws_status.get("input_documents")),
            key=f"s1_run_{campaign_id}",
        )

    if run_clicked:
        sigs = [s.strip() for s in sig_raw.split(",") if s.strip()] or None
        with st.spinner("Extracting sources & running authority-ranked reconciliation..."):
            try:
                plan = client.run_stage1(campaign_id, authorized_signatories=sigs, use_cache=use_cache)
                st.session_state["stage1_plan"] = plan
                st.toast("Stage 1 reconciliation complete!", icon="🎉")
                st.rerun()
            except Exception as exc:
                st.error(str(exc))

    plan = st.session_state.get("stage1_plan")
    if not plan:
        return

    st.divider()

    # Headline Contract Metrics
    line_items = plan.get("line_items", [])
    line_sum = sum(float(li.get("allocated_budget_usd") or 0.0) for li in line_items)
    io_cap = plan.get("total_approved_budget_usd")
    budget_ok = plan.get("budget_check_passed", True)
    terms = plan.get("contract_terms") or {}

    badge = status_badge_html("OK" if budget_ok else "MISMATCH")
    st.markdown(
        f"**{plan.get('campaign_name')}** · Client: **{plan.get('client_name')}** · "
        f"IO: `{plan.get('io_number') or 'N/A'}` &nbsp; {badge}",
        unsafe_allow_html=True,
    )
    st.caption(plan.get("budget_check_note", ""))

    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("Approved IO Ceiling", f"${io_cap:,.2f}" if io_cap is not None else "Unstated")
    m2.metric(
        "Allocated Line Sum",
        f"${line_sum:,.2f}",
        delta=f"${line_sum - io_cap:+,.2f} vs IO" if io_cap is not None and abs(line_sum - io_cap) > 0.01 else "Reconciled",
        delta_color="inverse" if not budget_ok else "normal",
    )
    m3.metric("Contract Flight", f"{plan.get('start_date') or '?'} → {plan.get('end_date') or '?'}")
    tol = terms.get("budget_variance_tolerance_pct")
    m4.metric("Variance Tolerance", f"{tol:.1f}%" if tol is not None else "0.0% (Hard Cap)")
    comm = plan.get("agency_commission_pct")
    m5.metric("Agency Commission", f"{comm:.1f}%" if comm is not None else "N/A")

    for warn in plan.get("warnings", []):
        st.warning(warn, icon="⚠️")

    # Tabs inside Stage 1
    t_lines, t_conflicts, t_amend, t_hitl = st.tabs(
        [
            f"📋 Reconciled Placements ({len(line_items)})",
            f"⚖️ Cross-Document Conflicts ({len(plan.get('cross_document_conflicts', []))})",
            f"📝 Amendments & Governance ({len(plan.get('applied_amendments', []))})",
            f"🧑‍⚖️ HITL Extra Specifications ({len(plan.get('extra_discovered_items', []))})",
        ]
    )

    with t_lines:
        if line_items:
            rows = []
            for li in line_items:
                fc = li.get("frequency_cap")
                fc_str = f"{fc['count']}/{fc['period']} ({fc['unit']})" if fc else li.get("frequency_cap_status", "missing")
                tags = ", ".join(
                    f"{t['type']}:{t.get('tag_id') or 'PENDING'} ({t['status']})"
                    for t in li.get("tracking", [])
                ) or "—"
                creatives = ", ".join(
                    f"{c.get('format') or '?'} {'/'.join(c.get('dimensions', []))} [{c.get('status') or 'unspecified'}]"
                    for c in li.get("creatives", [])
                ) or "—"
                age_str = (
                    f"{li.get('age_min')}-{li.get('age_max')}"
                    if li.get("age_min") or li.get("age_max")
                    else "—"
                )
                rows.append(
                    {
                        "Line ID": li["line_id"],
                        "Platform": f"{li['platform']}:{li['channel']}",
                        "Buy Type": li.get("buy_type") or "—",
                        "Budget ($)": float(li.get("allocated_budget_usd") or 0.0),
                        "Flight": f"{li.get('start_date') or '?'} → {li.get('end_date') or '?'}",
                        "Age": age_str,
                        "Geo Incl": ", ".join(li.get("geo_inclusions", [])),
                        "Geo Excl": ", ".join(li.get("geo_exclusions", [])) or "None",
                        "Freq Cap": fc_str,
                        "Tracking": tags,
                        "Creatives": creatives,
                        "Landing Page": li.get("landing_page_url") or "MISSING",
                    }
                )
            df_lines = pd.DataFrame(rows)
            st.dataframe(
                df_lines,
                use_container_width=True,
                hide_index=True,
                column_config={
                    "Budget ($)": st.column_config.NumberColumn(format="$%.2f"),
                },
            )

    with t_conflicts:
        conflicts = plan.get("cross_document_conflicts", [])
        if not conflicts:
            st.success("No cross-document conflicts detected.")
        else:
            c_rows = []
            for c in conflicts:
                sources_summary = "  |  ".join(
                    f"{v['source_file']} ({v['source_type']}): {v['value']}"
                    for v in c.get("values", [])
                )
                c_rows.append(
                    {
                        "Severity": c["severity"].upper(),
                        "Field Path": c["field_path"],
                        "Resolved Value": c.get("resolved_value") or "—",
                        "Competing Document Values": sources_summary,
                    }
                )
            st.dataframe(pd.DataFrame(c_rows), use_container_width=True, hide_index=True)

    with t_amend:
        col_left, col_right = st.columns(2)
        with col_left:
            st.markdown("##### Applied Post-IO Amendments")
            amends = plan.get("applied_amendments", [])
            if amends:
                for a in amends:
                    st.markdown(f"- `{a}`")
            else:
                st.caption("No post-IO amendments applied.")

            st.markdown("##### Brand Safety & Scoped Exclusions")
            for bsr in plan.get("brand_safety_rules", []):
                st.markdown(f"- 🛡️ {bsr}")
            for sc in plan.get("scoped_geo_exclusions", []):
                st.markdown(
                    f"- 🗺️ Exclude **{', '.join(sc.get('states', []))}** on channels `{sc.get('channels', [])}`"
                )

        with col_right:
            st.markdown("##### Pending / On-Hold Items")
            for p in plan.get("pending_items", []):
                blk = "🚫 BLOCKS LAUNCH" if p.get("blocks_launch") else "ℹ️ Non-blocking"
                st.markdown(
                    f"- **`{p['topic_key']}`** (`{p['status']}` · {blk}): {p['description']} *({p['source_file']})*"
                )
            st.markdown("##### Unverifiable / Manual Requirements")
            for uvr in plan.get("unverifiable_requirements", []):
                st.markdown(f"- 📌 {uvr}")

    with t_hitl:
        extras = plan.get("extra_discovered_items", [])
        if not extras:
            st.info("No uncategorized extra specifications require manual review.")
        else:
            st.caption(
                "Toggle approval below to promote out-of-schema clauses into `unverifiable_requirements` for Stage 2–4 QA tracking."
            )
            df_ext = pd.DataFrame(
                [
                    {
                        "Approve": bool(item.get("approved", False)),
                        "Key": item["proposed_key"],
                        "Extracted Specification": item["extracted_value"],
                        "Source File": item["source_file"],
                        "Why Important": item["reason_important"],
                    }
                    for item in extras
                ]
            )
            edited_ext = st.data_editor(
                df_ext,
                use_container_width=True,
                hide_index=True,
                disabled=["Key", "Extracted Specification", "Source File", "Why Important"],
                key=f"s1_extras_editor_{campaign_id}",
            )
            if st.button("✅ Save Approved Specifications", key=f"s1_save_ext_{campaign_id}"):
                selected_keys = edited_ext.loc[edited_ext["Approve"], "Key"].tolist()
                updated_plan = client.approve_stage1_extras(campaign_id, selected_keys)
                st.session_state["stage1_plan"] = updated_plan
                st.toast("Saved HITL specification approvals!", icon="✅")
                st.rerun()