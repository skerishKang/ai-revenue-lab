"""Lossy preview through the already-authorized PC command channel.

Used only when the official MeshCentral file download failed, after the
existing granted-root/reparse checks. The original PC file is never changed.
#tier-limit-keep: JPEG target is a command-response representation budget,
not a source file-size or administrator action limit.
"""
from __future__ import annotations

import base64

from padiem_ai_core.powershell_literal import ps_literal, ps_utf8_literal

_PREVIEW_MARKER = "PADIEM_PC_PREVIEW=image/jpeg:"


def preview_script(file_path: str) -> str:
    """Generate a compact JPEG from the requested image in PC memory."""
    return (
        "$ErrorActionPreference='Stop';"
        # The PC reads this script in its legacy code page: past ASCII the path
        # rides as UTF-8 Base64 so a Korean file name is not garbled.
        "$path=" + (ps_literal(file_path) if file_path.isascii() else ps_utf8_literal(file_path)) + ";"
        "Add-Type -AssemblyName System.Drawing;"
        "$src=[System.Drawing.Image]::FromFile($path);"
        "try {"
        " $maxDim=[Math]::Max($src.Width,$src.Height);"
        " $scale=[Math]::Min(1.0,1600.0/$maxDim);"
        " $codec=[System.Drawing.Imaging.ImageCodecInfo]::GetImageEncoders()"
        " | Where-Object { $_.MimeType -eq 'image/jpeg' } | Select-Object -First 1;"
        " $bytes=$null;"
        " for($pass=0;$pass -lt 5;$pass++){"
        "  $w=[int][Math]::Max(1,[Math]::Round($src.Width*$scale));"
        "  $h=[int][Math]::Max(1,[Math]::Round($src.Height*$scale));"
        "  $bmp=[System.Drawing.Bitmap]::new($w,$h);"
        "  try {"
        "   $g=[System.Drawing.Graphics]::FromImage($bmp);"
        "   try {$g.Clear([System.Drawing.Color]::White);"
        "    $g.DrawImage($src,0,0,$w,$h)}finally{$g.Dispose()};"
        "   foreach($quality in @(85,70,55)){"
        "    $stream=[System.IO.MemoryStream]::new();"
        "    $parameters=[System.Drawing.Imaging.EncoderParameters]::new(1);"
        "    try {"
        "     $parameters.Param[0]=[System.Drawing.Imaging.EncoderParameter]::new("
        "      [System.Drawing.Imaging.Encoder]::Quality,[long]$quality);"
        "     $bmp.Save($stream,$codec,$parameters);"
        "     $bytes=$stream.ToArray();"
        "    }finally{$parameters.Dispose();$stream.Dispose()};"
        "    if($bytes.Length -le 600000){break}"
        "   }"
        "  }finally{$bmp.Dispose()};"
        "  if($bytes.Length -le 600000){break};"
        "  $scale=$scale*0.8;"
        " };"
        " Write-Output ('" + _PREVIEW_MARKER + "'"
        " + [Convert]::ToBase64String($bytes));"
        "}finally{$src.Dispose()}"
    )


def preview_bytes(output: bytes) -> bytes | None:
    """Accept only a completed tagged JPEG, not transcript or other text."""
    if not isinstance(output, (bytes, bytearray)):
        return None
    for line in bytes(output).decode("utf-8", "replace").splitlines():
        if not line.startswith(_PREVIEW_MARKER):
            continue
        try:
            raw = base64.b64decode(line[len(_PREVIEW_MARKER):], validate=True)
        except ValueError:
            return None
        return raw if raw.startswith(bytes((0xFF, 0xD8, 0xFF))) else None
    return None
