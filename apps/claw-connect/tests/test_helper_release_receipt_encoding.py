"""The paired release reads its UTF-8 build receipt on Windows PowerShell 5.1."""
from pathlib import Path


def test_paired_assembly_reads_helper_receipt_as_utf8():
    script = Path(__file__).resolve().parents[1] / "assemble-windows-pc-helper-release.ps1"
    source = script.read_text(encoding="utf-8")
    assert "Get-Content -LiteralPath $HelperReceiptPath -Raw -Encoding UTF8" in source
