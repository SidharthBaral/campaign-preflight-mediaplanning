import hashlib
import json
import os
import re
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, List, Optional, Union, Dict

from fastapi import HTTPException, UploadFile

from .schemas import WorkspaceStatusResponse

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKSPACES_ROOT = Path(os.getenv("CAMPAIGN_WORKSPACES_DIR", str(REPO_ROOT / "workspaces")))

_SAFE_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{1,63}$")


def compute_canonical_plan_hash(plan_path: Path) -> str:
    canonical_obj = json.loads(plan_path.read_text(encoding="utf-8"))
    canonical_str = json.dumps(canonical_obj, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical_str.encode("utf-8")).hexdigest()[:12]


class CampaignWorkspace:
    """Manages isolated input, snapshot, and output directories for a single campaign."""

    def __init__(self, campaign_id: str) -> None:
        if not _SAFE_ID_RE.match(campaign_id):
            raise HTTPException(
                status_code=400,
                detail="Invalid campaign_id. Use 2-64 alphanumeric characters, hyphens, or underscores.",
            )
        self.campaign_id = campaign_id
        self.root = (WORKSPACES_ROOT / campaign_id).resolve()
        if WORKSPACES_ROOT.resolve() not in self.root.parents:
            raise HTTPException(status_code=400, detail="Invalid workspace path.")

        self.inputs_dir = self.root / "inputs"
        self.snapshots_dir = self.root / "snapshots"
        self.outputs_dir = self.root / "outputs"

    @property
    def plan_path(self) -> Path:
        return self.outputs_dir / "unified_campaign_plan.json"

    @property
    def gap_path(self) -> Path:
        return self.outputs_dir / "stage2_gap_report.json"

    @property
    def stage3_json_path(self) -> Path:
        return self.outputs_dir / "stage3_verification_report.json"

    @property
    def stage4_cert_json_path(self) -> Path:
        return self.outputs_dir / "stage4_launch_certificate.json"

    @property
    def email_log_path(self) -> Path:
        return self.outputs_dir / "email_dispatch_log.json"

    def ensure_dirs(self) -> None:
        self.inputs_dir.mkdir(parents=True, exist_ok=True)
        self.snapshots_dir.mkdir(parents=True, exist_ok=True)
        self.outputs_dir.mkdir(parents=True, exist_ok=True)

    def require_exists(self) -> None:
        if not self.root.exists():
            raise HTTPException(
                status_code=404,
                detail=f"Campaign workspace '{self.campaign_id}' not found.",
            )

    def save_uploads(self, files: List[UploadFile], target_dir: Path) -> List[str]:
        self.ensure_dirs()
        saved: List[str] = []
        for upload in files:
            raw_name = Path(upload.filename or "").name
            if not raw_name:
                continue
            dest = (target_dir / raw_name).resolve()
            if target_dir.resolve() not in dest.parents:
                raise HTTPException(status_code=400, detail=f"Unsafe filename '{raw_name}'.")
            with dest.open("wb") as out_f:
                shutil.copyfileobj(upload.file, out_f)
            saved.append(raw_name)
        return saved

    def load_snapshot_sources(self) -> List[Union[Path, Dict[str, Any]]]:
        self.require_exists()
        files = sorted(f for f in self.snapshots_dir.iterdir() if f.is_file())
        if not files:
            raise HTTPException(
                status_code=400,
                detail="No platform snapshot files uploaded yet. Upload JSON or CSV snapshots first.",
            )
        sources: List[Union[Path, Dict[str, Any]]] = []
        for f in files:
            if f.suffix.lower() == ".json":
                loaded = json.loads(f.read_text(encoding="utf-8"))
                if isinstance(loaded, list):
                    sources.extend(loaded)
                else:
                    sources.append(loaded)
            else:
                sources.append(f)
        return sources

    def status(self) -> WorkspaceStatusResponse:
        self.require_exists()
        mtime = datetime.fromtimestamp(self.root.stat().st_mtime, tz=timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        inputs = sorted(f.name for f in self.inputs_dir.iterdir() if f.is_file()) if self.inputs_dir.exists() else []
        snaps = sorted(f.name for f in self.snapshots_dir.iterdir() if f.is_file()) if self.snapshots_dir.exists() else []
        artifacts = sorted(f.name for f in self.outputs_dir.iterdir() if f.is_file()) if self.outputs_dir.exists() else []

        return WorkspaceStatusResponse(
            campaign_id=self.campaign_id,
            created_or_updated_utc=mtime,
            input_documents=inputs,
            platform_snapshots=snaps,
            completed_stages={
                "stage1_plan": self.plan_path.exists(),
                "stage2_gate": self.gap_path.exists(),
                "stage3_verification": self.stage3_json_path.exists(),
                "stage4_certification": self.stage4_cert_json_path.exists(),
            },
            available_artifacts=artifacts,
        )


def create_or_get_workspace(campaign_id: Optional[str] = None) -> CampaignWorkspace:
    cid = campaign_id.strip() if campaign_id and campaign_id.strip() else f"camp_{uuid.uuid4().hex[:10]}"
    ws = CampaignWorkspace(cid)
    ws.ensure_dirs()
    return ws


def list_all_workspaces() -> List[WorkspaceStatusResponse]:
    if not WORKSPACES_ROOT.exists():
        return []
    items: List[WorkspaceStatusResponse] = []
    for d in sorted(WORKSPACES_ROOT.iterdir()):
        if d.is_dir() and _SAFE_ID_RE.match(d.name):
            items.append(CampaignWorkspace(d.name).status())
    return items