"""#105: release scripts declare browser-child support in the install manifest.

The server runs the installed helper's ``--pc-browser-child`` mode only when
the verified manifest declares it, so every release from 0.3.0-rc8 on must
write the declaration, and the paired release script must refuse a bundle
that lacks it. Manifests written before the declaration stay valid.
"""
from __future__ import annotations

from pathlib import Path

CONNECT = Path(__file__).resolve().parents[1]
ASSEMBLER = (CONNECT / "assemble-windows-pc-helper-release.ps1").read_text(encoding="utf-8")
RELEASER = (CONNECT / "release-windows-paired-helper.ps1").read_text(encoding="utf-8")


def test_assembler_writes_the_capability_into_the_manifest():
    manifest = ASSEMBLER[ASSEMBLER.index("$Manifest = [ordered]@{"):ASSEMBLER.index("$ManifestFile")]
    assert "capabilities" in manifest
    assert "'pc-browser-child'" in manifest
    # Same two artifacts and schema as before: only an additive key.
    assert "schema = 1" in manifest and "artifacts = $Records" in manifest


def test_paired_release_refuses_a_manifest_without_the_capability():
    assert "capabilities" in RELEASER
    assert "pc-browser-child" in RELEASER
    assert "paired_manifest_capability_missing" in RELEASER
    check = RELEASER.index("paired_manifest_capability_missing")
    assert check < RELEASER.index("if($Publish)")
