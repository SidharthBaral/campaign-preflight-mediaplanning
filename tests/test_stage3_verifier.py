import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from campaign_preflight_mediaplanning.stage3_verifier import verify_platform_setup


def test_zenith_stage3_regression(tmp_path: Path) -> None:
    snapshots_path = ROOT / "tests" / "fixtures" / "zenith_mock_snapshots.json"
    platform_payloads = json.loads(snapshots_path.read_text(encoding="utf-8"))

    report = verify_platform_setup(
        unified_plan_path=ROOT / "unified_campaign_plan_claude.json",
        gap_report_path=ROOT / "stage2_gap_report_claude.json",
        platform_sources=platform_payloads,
        output_dir=tmp_path,
        prefix="test_zenith",
        verification_mode="pre_launch",
    )

    assert report.total_active_direct_loss_usd == 77221.87
    assert report.verified_active_direct_loss_usd == 74721.87
    assert report.unverified_active_direct_loss_usd == 2500.0
    assert report.total_latent_paused_loss_usd == 13825.62
    assert report.total_attribution_risk_usd == 120000.0
    assert report.active_compliance_flag_count == 4

    assert report.coverage.field_checks_evaluated == 59
    assert report.coverage.matched_count == 36
    assert report.coverage.field_mismatch_count == 14
    assert report.coverage.not_validatable_count == 9
    assert report.coverage.not_validatable_by_category == {
        "export_gap": 5,
        "pending_or_vague_plan": 2,
        "platform_feasibility_limit": 2,
    }

    assert len(report.amendment_propagation) == 6
    assert len([a for a in report.amendment_propagation if a.status == "applied"]) == 3
    assert len([a for a in report.amendment_propagation if a.status == "missed"]) == 3


def test_acme_stage3_regression(tmp_path: Path) -> None:
    snapshots_path = ROOT / "tests" / "fixtures" / "acme_mock_snapshots.json"
    platform_payloads = json.loads(snapshots_path.read_text(encoding="utf-8"))

    report = verify_platform_setup(
        unified_plan_path=ROOT / "unified_campaign_plan_gemini.json",
        gap_report_path=ROOT / "stage2_gap_report_gemini.json",
        platform_sources=platform_payloads,
        output_dir=tmp_path,
        prefix="test_acme",
        verification_mode="pre_launch",
    )

    # Zero cross-client bleed-over from Zenith Foods
    assert report.amendment_propagation == []
    assert report.coverage.unplanned_entity_count == 0
    assert report.unverified_active_direct_loss_usd == 0.0

    # Catches Google Search $25K vs $20K overspend ($4,600 after 2% tolerance),
    # Meta missing ['CA', 'NY'] exclusions (17.0% prior on $35K = $5,950), and Meta age 25-54 vs 24-38
    assert report.active_compliance_flag_count == 1
    assert report.total_active_direct_loss_usd > 0

    md_text = (tmp_path / "test_acme_verification_report.md").read_text(encoding="utf-8")
    assert "## 3. Post-IO Amendment Propagation Status (0 Amendments)" in md_text
    assert "- No post-IO amendments recorded in Stage 1." in md_text

# if __name__ == "__main__":
# import tempfile

# with tempfile.TemporaryDirectory() as tmp:
#     tmp_path = Path(tmp)
#     test_zenith_stage3_regression(tmp_path)
#     test_acme_stage3_regression(tmp_path)
# print("✅ All Stage 3 regression tests passed!")