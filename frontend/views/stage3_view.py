from typing import Any, Dict
import pandas as pd
import streamlit as st

from frontend.api_client import PreflightAPIClient
from frontend.styles import status_badge_html


def render_stage3_view(
    client: PreflightAPIClient,
    campaign_id: str,
    ws_status: Dict[str, Any],
) -> None:
    st.subheader("Stage 3 · Ad-Server Verification & Financial Exposure Engine")

    if not st.session_state.get("stage2_gate"):
        st.info("Complete Stage 1 and Stage 2 before running Stage 3 platform verification.")
        return

    with st.expander(
        f"📡 Platform Setup Snapshots ({len(ws_status.get('platform_snapshots', []))} uploaded)",
        expanded=not bool(ws_status.get("platform_snapshots")),
    ):
        snaps = ws_status.get("platform_snapshots", [])
        if snaps:
            st.caption("Uploaded snapshots: " + " · ".join(f"`{s}`" for s in snaps))
        else:
            st.info("Upload platform configuration exports (`.json` snapshot bundles or Google/Meta/DV360 `.csv` files).")

        new_snaps = st.file_uploader(
            "Upload Platform Snapshot Files",
            type=["json", "csv"],
            accept_multiple_files=True,
            key=f"s3_snap_up_{campaign_id}",
        )
        if new_snaps and st.button("⬆️ Save Platform Snapshots", key=f"s3_snap_btn_{campaign_id}"):
            with st.spinner("Uploading platform exports..."):
                client.upload_snapshots(campaign_id, new_snaps)
                st.toast("Platform snapshots uploaded!", icon="✅")
                st.rerun()

    c1, c2 = st.columns([2.2, 1.2])
    with c1:
        v_mode = st.selectbox(
            "Verification Mode",
            options=["pre_launch", "post_day_one_drift"],
            format_func=lambda m: "Pre-Launch Setup Audit (pre_launch)"
            if m == "pre_launch"
            else "Post-Day-1 Live Drift Audit (post_day_one_drift)",
            key=f"s3_mode_{campaign_id}",
        )
    with c2:
        st.write("")
        run_s3 = st.button(
            "🔍 Verify Platform Setup",
            type="primary",
            use_container_width=True,
            disabled=not bool(ws_status.get("platform_snapshots")),
            key=f"s3_run_{campaign_id}",
        )

    if run_s3:
        with st.spinner("Comparing platform snapshots against reconciled contract & Stage 2 gate..."):
            try:
                rep = client.run_stage3(campaign_id, verification_mode=v_mode)
                st.session_state["stage3_report"] = rep
                st.toast("Stage 3 verification complete!", icon="🔍")
                st.rerun()
            except Exception as exc:
                st.error(str(exc))

    rep = st.session_state.get("stage3_report")
    if not rep:
        return

    st.divider()

    if rep.get("gate_contradiction_alert"):
        st.markdown(
            f'<div class="callout-card callout-danger">'
            f"<strong>🚨 CRITICAL GATE CONTRADICTION:</strong> {rep['gate_contradiction_alert']}"
            f"</div>",
            unsafe_allow_html=True,
        )

    cov = rep.get("coverage", {})
    e1, e2, e3, e4, e5 = st.columns(5)
    e1.metric(
        "Active Direct Loss",
        f"${rep.get('total_active_direct_loss_usd', 0.0):,.2f}",
        delta=f"Unverified: ${rep.get('unverified_active_direct_loss_usd', 0.0):,.2f}",
        delta_color="inverse" if rep.get("total_active_direct_loss_usd", 0.0) > 0 else "off",
    )
    e2.metric("Attribution / Measurement Risk", f"${rep.get('total_attribution_risk_usd', 0.0):,.2f}")
    e3.metric("Latent (Paused) Exposure", f"${rep.get('total_latent_paused_loss_usd', 0.0):,.2f}")
    e4.metric("Active Compliance Flags", rep.get("active_compliance_flag_count", 0))
    e5.metric(
        "Checks Matched / Evaluated",
        f"{cov.get('matched_count', 0)} / {cov.get('field_checks_evaluated', 0)}",
        delta=f"{cov.get('field_mismatch_count', 0)} mismatches",
        delta_color="inverse" if cov.get("field_mismatch_count", 0) > 0 else "normal",
    )

    for w in rep.get("export_warnings", []):
        st.caption(f"⚠️ {w}")

    t_buckets, t_roots, t_amends, t_findings = st.tabs(
        [
            "💰 Exposure by Risk Bucket",
            "🧬 Root-Cause Attribution",
            f"📬 Post-IO Amendment Scorecard ({len(rep.get('amendment_propagation', []))})",
            f"🔎 Field-Level Findings ({len(rep.get('findings', []))})",
        ]
    )

    with t_buckets:
        buckets = rep.get("exposure_by_bucket", [])
        if not buckets:
            st.success("Zero financial or attribution exposure detected across active and paused entities!")
        else:
            df_b = pd.DataFrame(
                [
                    {
                        "Tier": b["tier"],
                        "Risk Bucket": b["bucket"],
                        "Findings": b["finding_count"],
                        "Active Low ($)": b["active_low_usd"],
                        "Active Expected ($)": b["active_expected_usd"],
                        "Active High ($)": b["active_high_usd"],
                        "Latent Paused ($)": b["latent_paused_expected_usd"],
                        "Client Borne ($)": b["client_expected_usd"],
                        "Agency Borne ($)": b["agency_expected_usd"],
                        "Unverified ($)": b["unverified_expected_usd"],
                    }
                    for b in buckets
                ]
            )
            st.dataframe(
                df_b,
                use_container_width=True,
                hide_index=True,
                column_config={
                    col: st.column_config.NumberColumn(format="$%.2f")
                    for col in df_b.columns
                    if "($)" in col
                },
            )
            chart_df = df_b.set_index("Risk Bucket")[["Active Expected ($)", "Latent Paused ($)"]]
            st.bar_chart(chart_df)

    with t_roots:
        rcs = rep.get("root_cause_summary", [])
        if not rcs:
            st.success("No mismatch root causes to report.")
        else:
            df_rc = pd.DataFrame(
                [
                    {
                        "Root Cause": r["root_cause"],
                        "Source Attribution": r["source_detail"],
                        "Findings": r["finding_count"],
                        "Affected Lines": ", ".join(r.get("affected_lines", [])),
                        "Active Direct Loss ($)": r["active_direct_loss_usd"],
                        "Loss Share (%)": r["loss_share_pct"],
                        "Latent Paused ($)": r["latent_paused_loss_usd"],
                        "Attribution Risk ($)": r["attribution_risk_usd"],
                    }
                    for r in rcs
                ]
            )
            st.dataframe(
                df_rc,
                use_container_width=True,
                hide_index=True,
                column_config={
                    "Active Direct Loss ($)": st.column_config.NumberColumn(format="$%.2f"),
                    "Latent Paused ($)": st.column_config.NumberColumn(format="$%.2f"),
                    "Attribution Risk ($)": st.column_config.NumberColumn(format="$%.2f"),
                    "Loss Share (%)": st.column_config.ProgressColumn(format="%.1f%%", min_value=0, max_value=100),
                },
            )

    with t_amends:
        amends = rep.get("amendment_propagation", [])
        if not amends:
            st.info("No post-IO amendments recorded in Stage 1.")
        else:
            for item in amends:
                badge = status_badge_html("OK" if item["status"] == "applied" else "MISMATCH")
                st.markdown(
                    f"- {badge} **{item['description']}** — *{item['evidence']}*",
                    unsafe_allow_html=True,
                )

        st.markdown("##### Unchecked Contractual & UI Controls")
        for ctrl in cov.get("unchecked_contractual_controls", []):
            st.markdown(f"- 🔍 `{ctrl}`")

    with t_findings:
        filter_status = st.radio(
            "Filter Findings",
            options=["mismatch", "not_validatable", "all"],
            horizontal=True,
            key=f"s3_filter_{campaign_id}",
        )
        raw_findings = rep.get("findings", [])
        filtered = [
            f for f in raw_findings if filter_status == "all" or f["status"] == filter_status
        ]
        df_find = pd.DataFrame(
            [
                {
                    "Finding ID": f["id"],
                    "Line": f.get("line_id") or "UNPLANNED/CAMPAIGN",
                    "State": f["entity_status"],
                    "Field": f["field"],
                    "Expected (Plan)": f["expected"],
                    "Actual (Platform)": f["actual"],
                    "Root Cause": f["root_cause"],
                    "Bucket": (f.get("exposure") or {}).get("bucket") or "—",
                    "Expected Risk ($)": float((f.get("exposure") or {}).get("expected_usd") or 0.0),
                    "Notes / Compliance": f.get("compliance_flag")
                    or f.get("not_validatable_reason")
                    or f.get("source_attribution")
                    or "—",
                }
                for f in filtered
            ]
        )
        st.dataframe(
            df_find,
            use_container_width=True,
            hide_index=True,
            column_config={
                "Expected Risk ($)": st.column_config.NumberColumn(format="$%.2f"),
            },
        )

    md_bytes = client.fetch_artifact_bytes(campaign_id, "stage3_verification_report.md")
    if md_bytes:
        st.download_button(
            "⬇️ Download Stage 3 Verification Report (.md)",
            data=md_bytes,
            file_name=f"{campaign_id}_stage3_verification_report.md",
            mime="text/markdown",
            key=f"s3_dl_md_{campaign_id}",
        )