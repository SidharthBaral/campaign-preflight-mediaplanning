# from typing import Any, Dict, List, Optional, Tuple
# import requests


# class PreflightAPIClient:
#     """HTTP client for the Campaign Preflight & Media-Planning Governance FastAPI service."""

#     def __init__(self, base_url: str = "http://127.0.0.1:8000") -> None:
#         self.base_url = base_url.rstrip("/")

#     def _handle(self, resp: requests.Response) -> Any:
#         if resp.status_code >= 400:
#             try:
#                 detail = resp.json().get("detail", resp.text)
#             except Exception:
#                 detail = resp.text
#             raise RuntimeError(f"API Error ({resp.status_code}): {detail}")
#         return resp.json()

#     def health(self) -> Tuple[bool, Dict[str, Any]]:
#         try:
#             r = requests.get(f"{self.base_url}/health", timeout=3)
#             if r.status_code == 200:
#                 return True, r.json()
#             return False, {"detail": r.text}
#         except Exception as exc:
#             return False, {"detail": str(exc)}

#     def list_campaigns(self) -> List[Dict[str, Any]]:
#         return self._handle(requests.get(f"{self.base_url}/api/v1/campaigns", timeout=10))

#     def create_campaign(
#         self,
#         campaign_id: Optional[str] = None,
#         uploaded_files: Optional[List[Any]] = None,
#     ) -> Dict[str, Any]:
#         data = {"campaign_id": campaign_id} if campaign_id else {}
#         files_payload = [
#             ("files", (f.name, f.getvalue(), f.type or "application/octet-stream"))
#             for f in (uploaded_files or [])
#         ]
#         return self._handle(
#             requests.post(
#                 f"{self.base_url}/api/v1/campaigns",
#                 data=data,
#                 files=files_payload or None,
#                 timeout=60,
#             )
#         )

#     def get_campaign(self, campaign_id: str) -> Dict[str, Any]:
#         return self._handle(
#             requests.get(f"{self.base_url}/api/v1/campaigns/{campaign_id}", timeout=10)
#         )

#     def upload_documents(self, campaign_id: str, uploaded_files: List[Any]) -> Dict[str, Any]:
#         files_payload = [
#             ("files", (f.name, f.getvalue(), f.type or "application/octet-stream"))
#             for f in uploaded_files
#         ]
#         return self._handle(
#             requests.post(
#                 f"{self.base_url}/api/v1/campaigns/{campaign_id}/documents",
#                 files=files_payload,
#                 timeout=60,
#             )
#         )

#     def upload_snapshots(self, campaign_id: str, uploaded_files: List[Any]) -> Dict[str, Any]:
#         files_payload = [
#             ("files", (f.name, f.getvalue(), f.type or "application/octet-stream"))
#             for f in uploaded_files
#         ]
#         return self._handle(
#             requests.post(
#                 f"{self.base_url}/api/v1/campaigns/{campaign_id}/snapshots",
#                 files=files_payload,
#                 timeout=60,
#             )
#         )

#     def run_stage1(
#         self,
#         campaign_id: str,
#         authorized_signatories: Optional[List[str]] = None,
#         use_cache: bool = True,
#     ) -> Dict[str, Any]:
#         payload = {
#             "authorized_signatories": authorized_signatories or None,
#             "use_cache": use_cache,
#         }
#         return self._handle(
#             requests.post(
#                 f"{self.base_url}/api/v1/campaigns/{campaign_id}/stage1/run",
#                 json=payload,
#                 timeout=300,
#             )
#         )

#     def approve_stage1_extras(
#         self,
#         campaign_id: str,
#         approved_keys: List[str],
#     ) -> Dict[str, Any]:
#         return self._handle(
#             requests.patch(
#                 f"{self.base_url}/api/v1/campaigns/{campaign_id}/stage1/extras",
#                 json={"approved_proposed_keys": approved_keys},
#                 timeout=30,
#             )
#         )

#     def run_stage2(
#         self,
#         campaign_id: str,
#         as_of_date: Optional[str] = None,
#         skip_llm: bool = False,
#     ) -> Dict[str, Any]:
#         return self._handle(
#             requests.post(
#                 f"{self.base_url}/api/v1/campaigns/{campaign_id}/stage2/run",
#                 json={"as_of_date": as_of_date or None, "skip_llm": skip_llm},
#                 timeout=180,
#             )
#         )

#     def update_stage2_waivers(
#         self,
#         campaign_id: str,
#         finding_ids: List[str],
#         waived_by: str,
#         status: str = "waived",
#     ) -> Dict[str, Any]:
#         return self._handle(
#             requests.patch(
#                 f"{self.base_url}/api/v1/campaigns/{campaign_id}/stage2/waivers",
#                 json={"finding_ids": finding_ids, "waived_by": waived_by, "status": status},
#                 timeout=30,
#             )
#         )

#     def preview_client_email(self, campaign_id: str) -> Dict[str, Any]:
#         return self._handle(
#             requests.get(
#                 f"{self.base_url}/api/v1/campaigns/{campaign_id}/stage2/email/preview",
#                 timeout=15,
#             )
#         )

#     def send_client_email(
#         self,
#         campaign_id: str,
#         to_emails: List[str],
#         cc_emails: List[str],
#         approved_by: str,
#         subject_override: str,
#         body_override: str,
#         dry_run: bool = True,
#     ) -> Dict[str, Any]:
#         return self._handle(
#             requests.post(
#                 f"{self.base_url}/api/v1/campaigns/{campaign_id}/stage2/email/send",
#                 json={
#                     "to_emails": to_emails,
#                     "cc_emails": cc_emails,
#                     "approved_by": approved_by,
#                     "subject_override": subject_override,
#                     "body_override": body_override,
#                     "dry_run": dry_run,
#                 },
#                 timeout=45,
#             )
#         )

#     def run_stage3(
#         self,
#         campaign_id: str,
#         verification_mode: str = "pre_launch",
#     ) -> Dict[str, Any]:
#         return self._handle(
#             requests.post(
#                 f"{self.base_url}/api/v1/campaigns/{campaign_id}/stage3/run",
#                 json={"verification_mode": verification_mode},
#                 timeout=120,
#             )
#         )

#     def preview_stage4(self, campaign_id: str) -> Dict[str, Any]:
#         return self._handle(
#             requests.post(
#                 f"{self.base_url}/api/v1/campaigns/{campaign_id}/stage4/preview",
#                 timeout=120,
#             )
#         )

#     def certify_stage4(
#         self,
#         campaign_id: str,
#         approved_by: str,
#         budget_resolution: str = "defer",
#         approved_action_ids: Optional[List[str]] = None,
#     ) -> Dict[str, Any]:
#         return self._handle(
#             requests.post(
#                 f"{self.base_url}/api/v1/campaigns/{campaign_id}/stage4/certify",
#                 json={
#                     "approved_by": approved_by,
#                     "budget_resolution": budget_resolution,
#                     "approved_action_ids": approved_action_ids,
#                 },
#                 timeout=120,
#             )
#         )

#     def fetch_artifact_bytes(self, campaign_id: str, filename: str) -> Optional[bytes]:
#         r = requests.get(
#             f"{self.base_url}/api/v1/campaigns/{campaign_id}/artifacts/{filename}",
#             timeout=20,
#         )
#         if r.status_code == 200:
#             return r.content
#         return None

#     def fetch_artifact_json(self, campaign_id: str, filename: str) -> Optional[Dict[str, Any]]:
#         r = requests.get(
#             f"{self.base_url}/api/v1/campaigns/{campaign_id}/artifacts/{filename}",
#             timeout=20,
#         )
#         if r.status_code == 200:
#             return r.json()
#         return None

from typing import Any, Dict, List, Optional, Tuple
import requests


class PreflightAPIClient:
    """HTTP client for the Campaign Preflight & Media-Planning Governance FastAPI service."""

    def __init__(self, base_url: str = "http://127.0.0.1:8000") -> None:
        self.base_url = base_url.rstrip("/")

    def _handle(self, resp: requests.Response) -> Any:
        if resp.status_code >= 400:
            try:
                detail = resp.json().get("detail", resp.text)
            except Exception:
                detail = resp.text
            raise RuntimeError(f"API Error ({resp.status_code}): {detail}")
        return resp.json()

    @staticmethod
    def _resolve_session_llm(explicit_cfg: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
        if explicit_cfg is not None:
            return explicit_cfg
        try:
            import streamlit as st

            if st.session_state.get("use_custom_llm", False):
                return st.session_state.get("active_llm_config")
        except Exception:
            pass
        return None

    def health(self) -> Tuple[bool, Dict[str, Any]]:
        try:
            r = requests.get(f"{self.base_url}/health", timeout=3)
            if r.status_code == 200:
                return True, r.json()
            return False, {"detail": r.text}
        except Exception as exc:
            return False, {"detail": str(exc)}

    def get_model_defaults(self) -> Dict[str, Any]:
        return self._handle(requests.get(f"{self.base_url}/api/v1/models/defaults", timeout=5))

    def test_model_connection(self, llm_config: Dict[str, Any]) -> Dict[str, Any]:
        return self._handle(
            requests.post(f"{self.base_url}/api/v1/models/test", json=llm_config, timeout=45)
        )

    def list_campaigns(self) -> List[Dict[str, Any]]:
        return self._handle(requests.get(f"{self.base_url}/api/v1/campaigns", timeout=10))

    def create_campaign(
        self,
        campaign_id: Optional[str] = None,
        uploaded_files: Optional[List[Any]] = None,
    ) -> Dict[str, Any]:
        data = {"campaign_id": campaign_id} if campaign_id else {}
        files_payload = [
            ("files", (f.name, f.getvalue(), f.type or "application/octet-stream"))
            for f in (uploaded_files or [])
        ]
        return self._handle(
            requests.post(
                f"{self.base_url}/api/v1/campaigns",
                data=data,
                files=files_payload or None,
                timeout=60,
            )
        )

    def get_campaign(self, campaign_id: str) -> Dict[str, Any]:
        return self._handle(
            requests.get(f"{self.base_url}/api/v1/campaigns/{campaign_id}", timeout=10)
        )

    def upload_documents(self, campaign_id: str, uploaded_files: List[Any]) -> Dict[str, Any]:
        files_payload = [
            ("files", (f.name, f.getvalue(), f.type or "application/octet-stream"))
            for f in uploaded_files
        ]
        return self._handle(
            requests.post(
                f"{self.base_url}/api/v1/campaigns/{campaign_id}/documents",
                files=files_payload,
                timeout=60,
            )
        )

    def upload_snapshots(self, campaign_id: str, uploaded_files: List[Any]) -> Dict[str, Any]:
        files_payload = [
            ("files", (f.name, f.getvalue(), f.type or "application/octet-stream"))
            for f in uploaded_files
        ]
        return self._handle(
            requests.post(
                f"{self.base_url}/api/v1/campaigns/{campaign_id}/snapshots",
                files=files_payload,
                timeout=60,
            )
        )

    def run_stage1(
        self,
        campaign_id: str,
        authorized_signatories: Optional[List[str]] = None,
        use_cache: bool = True,
        llm_config: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        payload = {
            "authorized_signatories": authorized_signatories or None,
            "use_cache": use_cache,
            "llm_config": self._resolve_session_llm(llm_config),
        }
        return self._handle(
            requests.post(
                f"{self.base_url}/api/v1/campaigns/{campaign_id}/stage1/run",
                json=payload,
                timeout=300,
            )
        )

    def approve_stage1_extras(
        self,
        campaign_id: str,
        approved_keys: List[str],
    ) -> Dict[str, Any]:
        return self._handle(
            requests.patch(
                f"{self.base_url}/api/v1/campaigns/{campaign_id}/stage1/extras",
                json={"approved_proposed_keys": approved_keys},
                timeout=30,
            )
        )

    def run_stage2(
        self,
        campaign_id: str,
        as_of_date: Optional[str] = None,
        skip_llm: bool = False,
        llm_config: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        return self._handle(
            requests.post(
                f"{self.base_url}/api/v1/campaigns/{campaign_id}/stage2/run",
                json={
                    "as_of_date": as_of_date or None,
                    "skip_llm": skip_llm,
                    "llm_config": self._resolve_session_llm(llm_config),
                },
                timeout=180,
            )
        )

    def update_stage2_waivers(
        self,
        campaign_id: str,
        finding_ids: List[str],
        waived_by: str,
        status: str = "waived",
    ) -> Dict[str, Any]:
        return self._handle(
            requests.patch(
                f"{self.base_url}/api/v1/campaigns/{campaign_id}/stage2/waivers",
                json={"finding_ids": finding_ids, "waived_by": waived_by, "status": status},
                timeout=30,
            )
        )

    def preview_client_email(self, campaign_id: str) -> Dict[str, Any]:
        return self._handle(
            requests.get(
                f"{self.base_url}/api/v1/campaigns/{campaign_id}/stage2/email/preview",
                timeout=15,
            )
        )

    def send_client_email(
        self,
        campaign_id: str,
        to_emails: List[str],
        cc_emails: List[str],
        approved_by: str,
        subject_override: str,
        body_override: str,
        dry_run: bool = True,
    ) -> Dict[str, Any]:
        return self._handle(
            requests.post(
                f"{self.base_url}/api/v1/campaigns/{campaign_id}/stage2/email/send",
                json={
                    "to_emails": to_emails,
                    "cc_emails": cc_emails,
                    "approved_by": approved_by,
                    "subject_override": subject_override,
                    "body_override": body_override,
                    "dry_run": dry_run,
                },
                timeout=45,
            )
        )

    def run_stage3(
        self,
        campaign_id: str,
        verification_mode: str = "pre_launch",
        llm_config: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        return self._handle(
            requests.post(
                f"{self.base_url}/api/v1/campaigns/{campaign_id}/stage3/run",
                json={
                    "verification_mode": verification_mode,
                    "llm_config": self._resolve_session_llm(llm_config),
                },
                timeout=120,
            )
        )

    def preview_stage4(self, campaign_id: str) -> Dict[str, Any]:
        return self._handle(
            requests.post(
                f"{self.base_url}/api/v1/campaigns/{campaign_id}/stage4/preview",
                timeout=120,
            )
        )

    def certify_stage4(
        self,
        campaign_id: str,
        approved_by: str,
        budget_resolution: str = "defer",
        approved_action_ids: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        return self._handle(
            requests.post(
                f"{self.base_url}/api/v1/campaigns/{campaign_id}/stage4/certify",
                json={
                    "approved_by": approved_by,
                    "budget_resolution": budget_resolution,
                    "approved_action_ids": approved_action_ids,
                },
                timeout=120,
            )
        )

    def fetch_artifact_bytes(self, campaign_id: str, filename: str) -> Optional[bytes]:
        r = requests.get(
            f"{self.base_url}/api/v1/campaigns/{campaign_id}/artifacts/{filename}",
            timeout=20,
        )
        if r.status_code == 200:
            return r.content
        return None

    def fetch_artifact_json(self, campaign_id: str, filename: str) -> Optional[Dict[str, Any]]:
        r = requests.get(
            f"{self.base_url}/api/v1/campaigns/{campaign_id}/artifacts/{filename}",
            timeout=20,
        )
        if r.status_code == 200:
            return r.json()
        return None