# import sys
# from pathlib import Path
# from typing import Optional
# import streamlit as st

# SRC_DIR = Path(__file__).resolve().parents[1]
# if str(SRC_DIR) not in sys.path:
#     sys.path.insert(0, str(SRC_DIR))

# from frontend.api_client import PreflightAPIClient
# from frontend.styles import inject_custom_css, render_pipeline_stepper
# from frontend.views import (
#     render_stage1_view,
#     render_stage2_view,
#     render_stage3_view,
#     render_stage4_view,
# )

# st.set_page_config(
#     page_title="Campaign Preflight & Governance Studio",
#     page_icon="🛡️",
#     layout="wide",
#     initial_sidebar_state="expanded",
# )

# inject_custom_css()


# def _hydrate_workspace_state(client: PreflightAPIClient, campaign_id: str) -> None:
#     """Loads saved JSON outputs from the backend whenever the active campaign workspace changes."""
#     if st.session_state.get("hydrated_campaign_id") == campaign_id:
#         return
#     st.session_state["stage1_plan"] = client.fetch_artifact_json(
#         campaign_id, "unified_campaign_plan.json"
#     )
#     st.session_state["stage2_gate"] = client.fetch_artifact_json(
#         campaign_id, "stage2_gap_report.json"
#     )
#     st.session_state["stage3_report"] = client.fetch_artifact_json(
#         campaign_id, "stage3_verification_report.json"
#     )
#     st.session_state["stage4_report"] = client.fetch_artifact_json(
#         campaign_id, "stage4_launch_certificate.json"
#     )
#     st.session_state["hydrated_campaign_id"] = campaign_id


# def main() -> None:
#     with st.sidebar:
#         st.markdown("### 🛡️ Preflight Control Plane")
#         api_url = st.text_input("FastAPI Base URL", value="http://127.0.0.1:8000")
#         client = PreflightAPIClient(api_url)

#         ok, health_info = client.health()
#         if ok:
#             st.success("API Connected", icon="🟢")
#         else:
#             st.error("API Offline — Start Uvicorn on port 8000", icon="🔴")
#             st.caption(str(health_info.get("detail", "")))
#             st.code("uv run uvicorn api.app:app --app-dir src --reload --port 8000", language="powershell")
#             return

#         st.divider()
#         workspaces = client.list_campaigns()
#         ws_ids = [w["campaign_id"] for w in workspaces]

#         st.markdown("#### 📁 Campaign Workspaces")
#         selected_ws: Optional[str] = None
#         if ws_ids:
#             default_idx = (
#                 ws_ids.index(st.session_state["active_campaign_id"])
#                 if st.session_state.get("active_campaign_id") in ws_ids
#                 else 0
#             )
#             selected_ws = st.selectbox(
#                 "Active Campaign",
#                 options=ws_ids,
#                 index=default_idx,
#             )
#             st.session_state["active_campaign_id"] = selected_ws

#         with st.expander("➕ Create New Campaign", expanded=not bool(ws_ids)):
#             new_cid = st.text_input(
#                 "Campaign ID Slug",
#                 placeholder="e.g., zenith_q1_2027 or acme_q4",
#             )
#             init_files = st.file_uploader(
#                 "Initial Packet Files (optional)",
#                 accept_multiple_files=True,
#                 key="sidebar_init_files",
#             )
#             if st.button("Create Workspace", type="primary", use_container_width=True):
#                 try:
#                     created = client.create_campaign(
#                         campaign_id=new_cid.strip() or None,
#                         uploaded_files=init_files,
#                     )
#                     st.session_state["active_campaign_id"] = created["campaign_id"]
#                     st.session_state["hydrated_campaign_id"] = None
#                     st.toast(f"Created workspace '{created['campaign_id']}'!", icon="✨")
#                     st.rerun()
#                 except Exception as exc:
#                     st.error(str(exc))

#         if selected_ws and st.button("🔄 Refresh Workspace State", use_container_width=True):
#             st.session_state["hydrated_campaign_id"] = None
#             st.rerun()

#     st.markdown(
#         """
#         <div class="hero-banner">
#             <div class="hero-title">🛡️ Campaign Preflight & Media-Planning Governance Studio</div>
#             <div class="hero-sub">
#                 Automated Contract Reconciliation · Launch Readiness Gating · Financial Exposure Verification · HITL Launch Certification
#             </div>
#         </div>
#         """,
#         unsafe_allow_html=True,
#     )

#     active_cid = st.session_state.get("active_campaign_id")
#     if not active_cid:
#         st.info("👈 Create your first campaign workspace in the sidebar to begin.")
#         return

#     _hydrate_workspace_state(client, active_cid)
#     ws_status = client.get_campaign(active_cid)
#     render_pipeline_stepper(ws_status.get("completed_stages", {}), active_cid)

#     tab1, tab2, tab3, tab4, tab_vault = st.tabs(
#         [
#             "1️⃣ Stage 1: Ingest & Merge",
#             "2️⃣ Stage 2: Readiness & Email",
#             "3️⃣ Stage 3: Exposure Audit",
#             "4️⃣ Stage 4: HITL Certification",
#             f"📦 Artifact Vault ({len(ws_status.get('available_artifacts', []))})",
#         ]
#     )

#     with tab1:
#         render_stage1_view(client, active_cid, ws_status)
#     with tab2:
#         render_stage2_view(client, active_cid)
#     with tab3:
#         render_stage3_view(client, active_cid, ws_status)
#     with tab4:
#         render_stage4_view(client, active_cid)
#     with tab_vault:
#         st.subheader(f"Generated Artifacts · `{active_cid}`")
#         artifacts = ws_status.get("available_artifacts", [])
#         if not artifacts:
#             st.caption("No output artifacts generated yet.")
#         else:
#             for fname in artifacts:
#                 col_f, col_btn = st.columns([3, 1])
#                 col_f.markdown(f"📄 **`{fname}`**")
#                 raw = client.fetch_artifact_bytes(active_cid, fname)
#                 if raw:
#                     col_btn.download_button(
#                         "⬇️ Download",
#                         data=raw,
#                         file_name=f"{active_cid}_{fname}",
#                         key=f"vault_dl_{active_cid}_{fname}",
#                         use_container_width=True,
#                     )


# if __name__ == "__main__":
#     main()



import sys
from pathlib import Path
from typing import Optional
import streamlit as st

SRC_DIR = Path(__file__).resolve().parents[1]
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from frontend.api_client import PreflightAPIClient
from frontend.settings_panel import (
    get_active_model_label,
    render_model_settings_sidebar,
)
from frontend.styles import inject_custom_css, render_pipeline_stepper
from frontend.views import (
    render_stage1_view,
    render_stage2_view,
    render_stage3_view,
    render_stage4_view,
)

st.set_page_config(
    page_title="Campaign Preflight & Governance Studio",
    page_icon="🛡️",
    layout="wide",
    initial_sidebar_state="expanded",
)

inject_custom_css()


def _hydrate_workspace_state(client: PreflightAPIClient, campaign_id: str) -> None:
    """Loads saved JSON outputs from the backend whenever the active campaign workspace changes."""
    if st.session_state.get("hydrated_campaign_id") == campaign_id:
        return
    st.session_state["stage1_plan"] = client.fetch_artifact_json(
        campaign_id, "unified_campaign_plan.json"
    )
    st.session_state["stage2_gate"] = client.fetch_artifact_json(
        campaign_id, "stage2_gap_report.json"
    )
    st.session_state["stage3_report"] = client.fetch_artifact_json(
        campaign_id, "stage3_verification_report.json"
    )
    st.session_state["stage4_report"] = client.fetch_artifact_json(
        campaign_id, "stage4_launch_certificate.json"
    )
    st.session_state["hydrated_campaign_id"] = campaign_id


def main() -> None:
    with st.sidebar:
        st.markdown("### 🛡️ Preflight Control Plane")
        api_url = st.text_input("FastAPI Base URL", value="http://127.0.0.1:8000")
        client = PreflightAPIClient(api_url)

        ok, health_info = client.health()
        if ok:
            st.success("API Connected", icon="🟢")
        else:
            st.error("API Offline — Start Uvicorn on port 8000", icon="🔴")
            st.caption(str(health_info.get("detail", "")))
            st.code("uv run uvicorn api.app:app --app-dir src --reload --port 8000", language="powershell")
            return

        # Model & API Key Settings Drawer
        render_model_settings_sidebar(client)
        st.caption(f"🤖 **Active LLM:** `{get_active_model_label()}`")

        st.divider()
        workspaces = client.list_campaigns()
        ws_ids = [w["campaign_id"] for w in workspaces]

        st.markdown("#### 📁 Campaign Workspaces")
        selected_ws: Optional[str] = None
        if ws_ids:
            default_idx = (
                ws_ids.index(st.session_state["active_campaign_id"])
                if st.session_state.get("active_campaign_id") in ws_ids
                else 0
            )
            selected_ws = st.selectbox(
                "Active Campaign",
                options=ws_ids,
                index=default_idx,
            )
            st.session_state["active_campaign_id"] = selected_ws

        with st.expander("➕ Create New Campaign", expanded=not bool(ws_ids)):
            new_cid = st.text_input(
                "Campaign ID Slug",
                placeholder="e.g., zenith_q1_2027 or acme_q4",
            )
            init_files = st.file_uploader(
                "Initial Packet Files (optional)",
                accept_multiple_files=True,
                key="sidebar_init_files",
            )
            if st.button("Create Workspace", type="primary", use_container_width=True):
                try:
                    created = client.create_campaign(
                        campaign_id=new_cid.strip() or None,
                        uploaded_files=init_files,
                    )
                    st.session_state["active_campaign_id"] = created["campaign_id"]
                    st.session_state["hydrated_campaign_id"] = None
                    st.toast(f"Created workspace '{created['campaign_id']}'!", icon="✨")
                    st.rerun()
                except Exception as exc:
                    st.error(str(exc))

        if selected_ws and st.button("🔄 Refresh Workspace State", use_container_width=True):
            st.session_state["hydrated_campaign_id"] = None
            st.rerun()

    st.markdown(
        """
        <div class="hero-banner">
            <div class="hero-title">🛡️ Campaign Preflight & Media-Planning Governance Studio</div>
            <div class="hero-sub">
                Automated Contract Reconciliation · Launch Readiness Gating · Financial Exposure Verification · HITL Launch Certification
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    active_cid = st.session_state.get("active_campaign_id")
    if not active_cid:
        st.info("👈 Create your first campaign workspace in the sidebar to begin.")
        return

    _hydrate_workspace_state(client, active_cid)
    ws_status = client.get_campaign(active_cid)
    render_pipeline_stepper(ws_status.get("completed_stages", {}), active_cid)

    tab1, tab2, tab3, tab4, tab_vault = st.tabs(
        [
            "1️⃣ Stage 1: Ingest & Merge",
            "2️⃣ Stage 2: Readiness & Email",
            "3️⃣ Stage 3: Exposure Audit",
            "4️⃣ Stage 4: HITL Certification",
            f"📦 Artifact Vault ({len(ws_status.get('available_artifacts', []))})",
        ]
    )

    with tab1:
        render_stage1_view(client, active_cid, ws_status)
    with tab2:
        render_stage2_view(client, active_cid)
    with tab3:
        render_stage3_view(client, active_cid, ws_status)
    with tab4:
        render_stage4_view(client, active_cid)
    with tab_vault:
        st.subheader(f"Generated Artifacts · `{active_cid}`")
        artifacts = ws_status.get("available_artifacts", [])
        if not artifacts:
            st.caption("No output artifacts generated yet.")
        else:
            for fname in artifacts:
                col_f, col_btn = st.columns([3, 1])
                col_f.markdown(f"📄 **`{fname}`**")
                raw = client.fetch_artifact_bytes(active_cid, fname)
                if raw:
                    col_btn.download_button(
                        "⬇️ Download",
                        data=raw,
                        file_name=f"{active_cid}_{fname}",
                        key=f"vault_dl_{active_cid}_{fname}",
                        use_container_width=True,
                    )


if __name__ == "__main__":
    main()