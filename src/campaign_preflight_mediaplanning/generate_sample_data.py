from pathlib import Path
import pandas as pd
from fpdf import FPDF


def create_sample_campaign_packet(output_dir: str = "sample_data"):
    out_path = Path(output_dir)
    out_path.mkdir(parents=True, exist_ok=True)

    # ---------------------------------------------------------
    # FILE 1: Messy Multi-Tab Excel Media Plan (1_Media_Plan_Q4.xlsx)
    # Deliberate Traps:
    # - Line items sum to $55,000 (conflicts with $50,000 in PDF IO!)
    # - Missing UTM tracking tag for Google Search
    # - Extra unmapped metrics ('Min_Viewability_Target', 'Brand_Lift_Study')
    # ---------------------------------------------------------
    media_plan_rows = [
        {
            "Channel / Platform": "FB/IG (Meta)",
            "Objective": "Brand Awareness",
            "Total_Line_Budget": "$35,000",
            "Daily_Cap": "$1,500",
            "Target_Segment": "Young professionals aged 24-38",
            "Geo_Include": "United States",
            "UTM_Tag": "utm_campaign=acme_q4_meta_aware",
            "Min_Viewability_Target": "70% MRC Standard",
            "Brand_Lift_Study": "Enabled (Kantar)",
        },
        {
            "Channel / Platform": "Google AdWords",
            "Objective": "Conversions",
            "Total_Line_Budget": "$20,000",
            "Daily_Cap": "$1,000",
            "Target_Segment": "In-Market Software Buyers",
            "Geo_Include": "United States",
            "UTM_Tag": None,  # Intentional missing input!
            "Min_Viewability_Target": "N/A",
            "Brand_Lift_Study": "No",
        },
    ]

    notes_rows = [
        {"Note_ID": "FN-1", "Instruction": "Campaign flight runs from 2026-12-15 to 2027-01-15."},
        {"Note_ID": "FN-2", "Instruction": "Exclude New York and California from all paid social placements."},
        {"Note_ID": "FN-3", "Instruction": "Pacing must be set to Standard across all ad sets."},
    ]

    excel_path = out_path / "1_Media_Plan_Q4.xlsx"
    with pd.ExcelWriter(excel_path, engine="openpyxl") as writer:
        pd.DataFrame(media_plan_rows).to_excel(writer, sheet_name="Line_Items", index=False)
        pd.DataFrame(notes_rows).to_excel(writer, sheet_name="Footnotes_&_Rules", index=False)

    print(f"✅ Created {excel_path}")

    # ---------------------------------------------------------
    # FILE 2: Signed PDF Insertion Order (2_Signed_IO_AcmeCorp.pdf)
    # Deliberate Traps:
    # - States Total Approved Budget = $50,000 (conflicts with Excel's $55,000!)
    # - States Start Date = 2026-12-10 (conflicts with Excel's 2026-12-15!)
    # ---------------------------------------------------------
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 16)
    pdf.cell(0, 10, "INSERTION ORDER (IO-2026-9941)", ln=True)

    pdf.set_font("Helvetica", size=11)
    pdf.ln(5)
    io_lines = [
        "Advertiser / Client: Acme Cloud Corp",
        "Campaign Name: Acme Q4 Enterprise Growth Push",
        "IO Reference Number: IO-2026-9941",
        "Contract Flight Dates: 2026-12-10 to 2027-01-15",
        "Total Approved Investment: $50,000.00 USD (Hard Cap - Do Not Exceed)",
        "Billing Terms: Net 30 upon monthly impression delivery report.",
        "",
        "Special Legal & Brand Safety Clauses:",
        "- Zero ads permitted on mobile gaming apps or unmoderated user forums.",
        "- Competitor Ad Blocking: Block inventory adjacent to 'CloudRival' and 'SkySync'.",
        "",
        "Authorized Client Signature: /s/ Jane Doe, VP Marketing (Signed 2026-12-01)",
    ]
    for line in io_lines:
        pdf.cell(0, 8, line, ln=True)

    pdf_path = out_path / "2_Signed_IO_AcmeCorp.pdf"
    pdf.output(str(pdf_path))
    print(f"✅ Created {pdf_path}")

    # ---------------------------------------------------------
    # FILE 3: Last-Minute Client Email Brief (3_Client_Email_Amendment.txt)
    # Deliberate Traps:
    # - Adds Frequency Cap ('3 impressions per week') not found in Excel or PDF
    # - Adds an extra custom rule ('Weather Trigger Pause') for HITL discovery!
    # ---------------------------------------------------------
    email_text = """From: jane.doe@acmecorp.com
To: adops-team@agency.com
Subject: URGENT: Final tweaks for Acme Q4 Enterprise Growth Push (IO-2026-9941)

Hi Team,

Before you push the Q4 campaign live, please make sure these two final requests are applied:
1. Frequency Cap: Please strictly cap ad exposure at 3 impressions per week per user on Meta so we don't fatigue enterprise leads.
2. Custom Weather Rule: Only serve East Coast weather-adaptive banners when local temperature drops below 40F.

Thanks,
Jane
"""
    email_path = out_path / "3_Client_Email_Amendment.txt"
    email_path.write_text(email_text, encoding="utf-8")
    print(f"✅ Created {email_path}")


if __name__ == "__main__":
    create_sample_campaign_packet()
    print("\n🎉 Sample campaign packet generated in 'sample_data/'!")