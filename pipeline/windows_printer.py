"""Windows silent photo printing and saved Epson DEVMODE profile management."""

import base64
import ctypes
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import tempfile
from typing import Any, Dict, List, Optional
from PIL import Image, ImageEnhance


PREFERRED_PHOTO_PRINTER = "EPSON L3110 Series"
DEFAULT_PROFILE_DIR = Path(__file__).resolve().parent.parent / "outputs"
PROFILE_DEVMODE_FILENAME = "printer_profile_devmode.bin"
PROFILE_META_FILENAME = "printer_profile.json"

_PS_DEVMODE_CS = r"""
Add-Type -AssemblyName System.Drawing
Add-Type -AssemblyName System.Printing
Add-Type -AssemblyName ReachFramework

$csDevMode = @"
using System;
using System.ComponentModel;
using System.Runtime.InteropServices;

public static class Win32DevMode {
    [DllImport("winspool.drv", CharSet = CharSet.Unicode, SetLastError = true)]
    public static extern bool OpenPrinter(string pPrinterName, out IntPtr phPrinter, IntPtr pDefault);

    [DllImport("winspool.drv", SetLastError = true)]
    public static extern bool ClosePrinter(IntPtr hPrinter);

    [DllImport("winspool.drv", CharSet = CharSet.Unicode, SetLastError = true)]
    public static extern int DocumentProperties(
        IntPtr hwnd, IntPtr hPrinter, string pDeviceName,
        IntPtr pDevModeOutput, IntPtr pDevModeInput, int fMode);

    [DllImport("kernel32.dll", SetLastError = true)]
    public static extern IntPtr GlobalAlloc(uint uFlags, UIntPtr dwBytes);

    [DllImport("kernel32.dll", SetLastError = true)]
    public static extern IntPtr GlobalLock(IntPtr hMem);

    [DllImport("kernel32.dll", SetLastError = true)]
    public static extern bool GlobalUnlock(IntPtr hMem);

    [DllImport("kernel32.dll", SetLastError = true)]
    public static extern IntPtr GlobalFree(IntPtr hMem);

    public const int DM_OUT_BUFFER = 2;
    public const int DM_IN_PROMPT = 4;
    public const int DM_IN_BUFFER = 8;

    public static IntPtr BytesToHGlobal(byte[] data) {
        IntPtr hMem = GlobalAlloc(0x0042, (UIntPtr)data.Length);
        if (hMem == IntPtr.Zero) throw new Win32Exception(Marshal.GetLastWin32Error());
        IntPtr ptr = GlobalLock(hMem);
        try {
            Marshal.Copy(data, 0, ptr, data.Length);
        } finally {
            GlobalUnlock(hMem);
        }
        return hMem;
    }

    public static byte[] EditWithDialog(IntPtr hwnd, string printerName, byte[] seedDevMode, out int rc) {
        IntPtr hPrinter;
        if (!OpenPrinter(printerName, out hPrinter, IntPtr.Zero))
            throw new Win32Exception(Marshal.GetLastWin32Error());
        try {
            int size = DocumentProperties(hwnd, hPrinter, printerName, IntPtr.Zero, IntPtr.Zero, 0);
            if (size <= 0) throw new Exception("DocumentProperties size query failed: " + size);
            IntPtr pOut = Marshal.AllocHGlobal(size);
            IntPtr pIn = IntPtr.Zero;
            try {
                int mode = DM_OUT_BUFFER | DM_IN_PROMPT;
                if (seedDevMode != null && seedDevMode.Length == size) {
                    pIn = Marshal.AllocHGlobal(size);
                    Marshal.Copy(seedDevMode, 0, pIn, size);
                    mode |= DM_IN_BUFFER;
                }
                rc = DocumentProperties(hwnd, hPrinter, printerName, pOut, pIn, mode);
                if (rc != 1) return null;
                byte[] outBytes = new byte[size];
                Marshal.Copy(pOut, outBytes, 0, size);
                return outBytes;
            } finally {
                Marshal.FreeHGlobal(pOut);
                if (pIn != IntPtr.Zero) Marshal.FreeHGlobal(pIn);
            }
        } finally {
            ClosePrinter(hPrinter);
        }
    }
}
"@
Add-Type -TypeDefinition $csDevMode
"""

_PS_BUILD_BASELINE_FN = r"""
function Get-PhotoBaselineDevMode(
    [string]$printerName,
    [string]$prefSize = "psk:ISOA4",
    [string]$prefMedia = "ns0000:EpsonPhotoPaperGlossy",
    [string]$prefQual = "ns0000:HighQuality",
    [string]$prefColor = "psk:Color"
) {
    $psvr = New-Object System.Printing.LocalPrintServer
    $pq = $psvr.GetPrintQueue($printerName)
    $tkt = $pq.DefaultPrintTicket.Clone()
    $ms = $tkt.GetXmlStream()
    $docXml = New-Object System.Xml.XmlDocument
    $docXml.Load($ms)
    $ns = New-Object System.Xml.XmlNamespaceManager($docXml.NameTable)
    $ns.AddNamespace("psf", "http://schemas.microsoft.com/windows/2003/08/printing/printschemaframework")
    $ns.AddNamespace("psk", "http://schemas.microsoft.com/windows/2003/08/printing/printschemakeywords")
    $ns.AddNamespace("ns0000", "http://schema.epson.net/printschema/business/v100")

    $capXml = New-Object System.Xml.XmlDocument
    $capStream = $pq.GetPrintCapabilitiesAsXml()
    $capXml.Load($capStream)

    $targets = @(
        @("psk:PageMediaSize", @($prefSize, "psk:ISOA4")),
        @("psk:PageMediaType", @($prefMedia, "ns0000:EpsonPhotoPaperGlossy", "psk:PhotographicGlossy", "psk:Photographic", "psk:Plain")),
        @("psk:PageOutputQuality", @($prefQual, "ns0000:HighQuality", "psk:High", "psk:Photographic", "ns0000:Standard")),
        @("psk:PageOutputColor", @($prefColor, "psk:Color")),
        @("psk:PageOrientation", @("psk:Portrait")),
        @("psk:PageColorManagement", @("psk:Driver"))
    )
    foreach ($pair in $targets) {
        $feat = $pair[0]
        $optNode = $docXml.SelectSingleNode("//psf:Feature[@name='$feat']/psf:Option", $ns)
        if ($optNode -ne $null) {
            foreach ($cand in $pair[1]) {
                if (-not $cand) { continue }
                $supported = $capXml.SelectSingleNode("//psf:Feature[@name='$feat']/psf:Option[@name='$cand']", $ns)
                if ($supported -ne $null) {
                    $optNode.SetAttribute("name", $cand)
                    break
                }
            }
        }
    }

    $outMs = New-Object System.IO.MemoryStream
    $docXml.Save($outMs)
    $outMs.Position = 0
    $newTkt = New-Object System.Printing.PrintTicket($outMs)
    $conv = New-Object System.Printing.Interop.PrintTicketConverter($printerName, 1)
    try {
        return $conv.ConvertPrintTicketToDevMode($newTkt, [System.Printing.Interop.BaseDevModeType]::UserDefault)
    } finally {
        $conv.Dispose()
    }
}

function Read-DevModeSummary([string]$printerName, [byte[]]$devBytes) {
    $conv = New-Object System.Printing.Interop.PrintTicketConverter($printerName, 1)
    try {
        $tkt = $conv.ConvertDevModeToPrintTicket($devBytes)
        $bMs = $tkt.GetXmlStream()
        $bXml = New-Object System.Xml.XmlDocument
        $bXml.Load($bMs)
        $ns = New-Object System.Xml.XmlNamespaceManager($bXml.NameTable)
        $ns.AddNamespace("psf", "http://schemas.microsoft.com/windows/2003/08/printing/printschemaframework")
        $ns.AddNamespace("psk", "http://schemas.microsoft.com/windows/2003/08/printing/printschemakeywords")
        $ns.AddNamespace("ns0000", "http://schema.epson.net/printschema/business/v100")

        $res = @{}
        foreach ($f in @("psk:PageMediaSize", "psk:PageMediaType", "psk:PageOutputQuality", "psk:PageOutputColor")) {
            $o = $bXml.SelectSingleNode("//psf:Feature[@name='$f']/psf:Option", $ns)
            $res[$f] = if ($o -ne $null) { $o.GetAttribute("name") } else { "" }
        }
        return $res
    } finally {
        $conv.Dispose()
    }
}
"""


def get_desktop_name() -> str:
    """Return the current Win32 desktop name ('Default' when interactive, or sandbox name)."""
    try:
        user32 = ctypes.windll.user32
        hdesk = user32.GetThreadDesktop(ctypes.windll.kernel32.GetCurrentThreadId())
        buf = ctypes.create_unicode_buffer(256)
        need = ctypes.c_ulong()
        if user32.GetUserObjectInformationW(hdesk, 2, buf, ctypes.sizeof(buf), ctypes.byref(need)):
            return buf.value or "Default"
    except Exception:
        pass
    return "Default"


def is_interactive_desktop() -> bool:
    """True when the server runs on the user's interactive Windows Default desktop."""
    return get_desktop_name().lower() == "default"


def _encode_ps(script: str) -> str:
    return base64.b64encode(script.encode("utf-16le")).decode("ascii")


def _ps_quote(value: str) -> str:
    return value.replace("'", "''")


def _run_ps(script: str, timeout: int = 30, sta: bool = False) -> subprocess.CompletedProcess:
    cmd = ["powershell", "-NoProfile"]
    if sta:
        cmd.append("-STA")
    cmd.extend(["-EncodedCommand", _encode_ps(script)])
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def _profile_paths(profile_dir: Optional[Path] = None) -> tuple[Path, Path]:
    base = Path(profile_dir) if profile_dir else DEFAULT_PROFILE_DIR
    return base / PROFILE_DEVMODE_FILENAME, base / PROFILE_META_FILENAME


def _load_profile_meta(meta_path: Path) -> Dict[str, Any]:
    if not meta_path.is_file():
        return {}
    try:
        return json.loads(meta_path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def list_printers() -> Dict[str, Any]:
    """List installed Windows printers and the current default printer."""
    ps_script = (
        "Add-Type -AssemblyName System.Drawing\n"
        "$doc = New-Object System.Drawing.Printing.PrintDocument\n"
        "$def = $doc.PrinterSettings.PrinterName\n"
        "$all = @([System.Drawing.Printing.PrinterSettings]::InstalledPrinters)\n"
        "@{ default = $def; printers = $all } | ConvertTo-Json -Compress"
    )
    try:
        res = _run_ps(ps_script, timeout=10)
        if res.returncode != 0:
            return {"default": None, "printers": []}
        data = json.loads(res.stdout.strip() or "{}")
        printers = data.get("printers") or []
        if isinstance(printers, str):
            printers = [printers]
        return {"default": data.get("default"), "printers": printers}
    except Exception:
        return {"default": None, "printers": []}


def select_target_printer(
    requested_printer: Optional[str] = None,
    printers_info: Optional[Dict[str, Any]] = None,
    profile_meta: Optional[Dict[str, Any]] = None,
) -> Optional[str]:
    """Choose the best printer: explicit > saved profile > EPSON L3110 > any EPSON > Windows default."""
    if requested_printer and requested_printer.strip():
        return requested_printer.strip()

    info = printers_info or {}
    installed: List[str] = list(info.get("printers") or [])

    saved_printer = (profile_meta or {}).get("printer")
    if saved_printer and (not installed or saved_printer in installed):
        return saved_printer

    if PREFERRED_PHOTO_PRINTER in installed:
        return PREFERRED_PHOTO_PRINTER

    for name in installed:
        if "epson" in name.lower():
            return name

    return info.get("default") or (installed[0] if installed else None)


DEFAULT_DRIVER_PREFS = {
    "media_size": "psk:ISOA4",
    "media_type": "ns0000:EpsonPhotoPaperGlossy",
    "quality": "ns0000:HighQuality",
    "color": "psk:Color",
    "copies": 1,
}

DEFAULT_TONE = {
    "enabled": True,
    "brightness": 15,
    "contrast": 0,
    "saturation": 0,
    "vivid": True,
}

PRINT_OPTION_CHOICES = {
    "media_size": [
        {"value": "psk:ISOA4", "label": "A4 (210 × 297 mm)"},
        {"value": "psk:NorthAmericaLetter", "label": "Letter (8.5 × 11 in)"},
    ],
    "media_type": [
        {"value": "ns0000:EpsonPhotoPaperGlossy", "label": "Photo Paper Glossy"},
        {"value": "psk:PhotographicHighGloss", "label": "Ultra Glossy Photo Paper"},
        {"value": "psk:PhotographicSemiGloss", "label": "Photo Paper Semi-Gloss"},
        {"value": "psk:PhotographicMatte", "label": "Matte Photo Paper"},
        {"value": "psk:HighResolution", "label": "High Resolution Paper"},
        {"value": "psk:Plain", "label": "Plain Paper"},
    ],
    "quality": [
        {"value": "ns0000:HighQuality", "label": "High Quality"},
        {"value": "ns0000:StandardVivid", "label": "Standard Vivid"},
        {"value": "ns0000:Standard", "label": "Standard"},
        {"value": "ns0000:Draft", "label": "Draft"},
    ],
    "color": [
        {"value": "psk:Color", "label": "Color"},
        {"value": "psk:Monochrome", "label": "Black / Grayscale"},
    ],
}


def _get_driver_prefs(meta: Dict[str, Any]) -> Dict[str, Any]:
    raw = meta.get("driver_prefs")
    prefs = dict(DEFAULT_DRIVER_PREFS)
    if isinstance(raw, dict):
        for k in ("media_size", "media_type", "quality", "color"):
            if isinstance(raw.get(k), str) and raw[k].strip():
                prefs[k] = raw[k].strip()
        try:
            prefs["copies"] = max(1, min(20, int(raw.get("copies", 1))))
        except Exception:
            prefs["copies"] = 1
    return prefs


def _get_tone(meta: Dict[str, Any], has_saved: bool) -> Dict[str, Any]:
    raw = meta.get("tone")
    if isinstance(raw, dict):
        return {
            "enabled": bool(raw.get("enabled", not has_saved)),
            "brightness": max(-25, min(25, int(raw.get("brightness", 15)))),
            "contrast": max(-25, min(25, int(raw.get("contrast", 0)))),
            "saturation": max(-25, min(25, int(raw.get("saturation", 0)))),
            "vivid": bool(raw.get("vivid", True)),
        }
    return {
        "enabled": not has_saved,
        "brightness": 15,
        "contrast": 0,
        "saturation": 0,
        "vivid": True,
    }


def save_manual_print_settings(
    *,
    printer: Optional[str] = None,
    media_size: Optional[str] = None,
    media_type: Optional[str] = None,
    quality: Optional[str] = None,
    color: Optional[str] = None,
    copies: Optional[int] = None,
    tone_enabled: Optional[bool] = None,
    brightness: Optional[int] = None,
    contrast: Optional[int] = None,
    saturation: Optional[int] = None,
    vivid: Optional[bool] = None,
    use_saved_devmode: Optional[bool] = None,
    profile_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Persist manual driver + tone print preferences cleanly without needing a popup."""
    devmode_path, meta_path = _profile_paths(profile_dir)
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    meta = _load_profile_meta(meta_path)
    has_saved = devmode_path.is_file() and devmode_path.stat().st_size > 220

    if printer is not None and printer.strip():
        meta["preferred_printer"] = printer.strip()

    prefs = _get_driver_prefs(meta)
    if media_size is not None and media_size.strip():
        prefs["media_size"] = media_size.strip()
    if media_type is not None and media_type.strip():
        prefs["media_type"] = media_type.strip()
    if quality is not None and quality.strip():
        prefs["quality"] = quality.strip()
    if color is not None and color.strip():
        prefs["color"] = color.strip()
    if copies is not None:
        prefs["copies"] = max(1, min(20, int(copies)))
    meta["driver_prefs"] = prefs

    tone = _get_tone(meta, has_saved)
    if tone_enabled is not None:
        tone["enabled"] = bool(tone_enabled)
    if brightness is not None:
        tone["brightness"] = max(-25, min(25, int(brightness)))
    if contrast is not None:
        tone["contrast"] = max(-25, min(25, int(contrast)))
    if saturation is not None:
        tone["saturation"] = max(-25, min(25, int(saturation)))
    if vivid is not None:
        tone["vivid"] = bool(vivid)
    meta["tone"] = tone

    if use_saved_devmode is not None:
        meta["use_saved_devmode"] = bool(use_saved_devmode)

    meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return get_printer_profile_status(profile_dir)


def reset_manual_print_settings(profile_dir: Optional[Path] = None) -> Dict[str, Any]:
    """Reset manual print tweaks back to Dad-Proof Glossy A4 defaults."""
    _, meta_path = _profile_paths(profile_dir)
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    meta = _load_profile_meta(meta_path)
    meta["driver_prefs"] = dict(DEFAULT_DRIVER_PREFS)
    meta["tone"] = dict(DEFAULT_TONE)
    meta["use_saved_devmode"] = False
    meta.pop("preferred_printer", None)
    meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return get_printer_profile_status(profile_dir)


def set_print_tone(
    enabled: bool,
    brightness: int = 15,
    vivid: bool = True,
    contrast: int = 0,
    saturation: int = 0,
    profile_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Persist print-time brightness/contrast/saturation/vivid compensation settings."""
    return save_manual_print_settings(
        tone_enabled=enabled,
        brightness=brightness,
        contrast=contrast,
        saturation=saturation,
        vivid=vivid,
        profile_dir=profile_dir,
    )


def _prepare_print_image(image_path: Path, tone: Dict[str, Any]) -> tuple[Path, Optional[Path]]:
    """Apply glossy print tone tweaks to a temporary copy when enabled."""
    if not tone.get("enabled"):
        return image_path, None
    b = int(tone.get("brightness", 0))
    c = int(tone.get("contrast", 0))
    s = int(tone.get("saturation", 0))
    vivid = bool(tone.get("vivid", False))
    if b == 0 and c == 0 and s == 0 and not vivid:
        return image_path, None

    with Image.open(image_path) as im:
        out = im.convert("RGB")
        if b != 0:
            factor_b = max(0.75, min(1.30, 1.0 + b * 0.008))
            out = ImageEnhance.Brightness(out).enhance(factor_b)
        if c != 0:
            factor_c = max(0.75, min(1.30, 1.0 + c * 0.010))
            out = ImageEnhance.Contrast(out).enhance(factor_c)
        sat_factor = (1.10 if vivid else 1.0) + s * 0.012
        sat_factor = max(0.0, min(1.60, sat_factor))
        if abs(sat_factor - 1.0) > 1e-4:
            out = ImageEnhance.Color(out).enhance(sat_factor)

        tmp_fd, tmp_name = tempfile.mkstemp(prefix="print_sheet_", suffix=".jpg")
        try:
            import os
            os.close(tmp_fd)
        except OSError:
            pass
        tmp_path = Path(tmp_name)
        out.save(tmp_path, format="JPEG", quality=98, dpi=(300, 300))
        return tmp_path, tmp_path


def get_printer_profile_status(profile_dir: Optional[Path] = None) -> Dict[str, Any]:
    """Return installed printers, target, manual driver/tone settings, and popup support."""
    devmode_path, meta_path = _profile_paths(profile_dir)
    info = list_printers()
    meta = _load_profile_meta(meta_path)
    has_saved = devmode_path.is_file() and devmode_path.stat().st_size > 220

    preferred = meta.get("preferred_printer")
    installed = list(info.get("printers") or [])
    if preferred and (not installed or preferred in installed):
        target = preferred
    else:
        target = select_target_printer(None, info, meta if has_saved else None)

    saved_matches = has_saved and bool(meta.get("printer") == target)
    use_saved = bool(meta.get("use_saved_devmode", saved_matches)) and saved_matches

    return {
        "target_printer": target,
        "default_windows_printer": info.get("default"),
        "printers": installed,
        "has_saved_profile": saved_matches,
        "use_saved_devmode": use_saved,
        "saved_printer": meta.get("printer") if has_saved else None,
        "saved_at": meta.get("saved_at") if has_saved else None,
        "summary": meta.get("summary") if has_saved else None,
        "can_configure_popup": is_interactive_desktop(),
        "desktop_name": get_desktop_name(),
        "driver_prefs": _get_driver_prefs(meta),
        "tone": _get_tone(meta, use_saved),
        "options": PRINT_OPTION_CHOICES,
    }


def print_image_silently(
    image_path: Path,
    printer_name: Optional[str] = None,
    profile_dir: Optional[Path] = None,
    media_size: Optional[str] = None,
    media_type: Optional[str] = None,
    quality: Optional[str] = None,
    color: Optional[str] = None,
    copies: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Send the 300 DPI A4 sheet directly to the photo printer with zero popups.
    Applies either the saved binary DEVMODE profile or the configured driver prefs + tone.
    """
    if not Path(image_path).is_file():
        raise FileNotFoundError(f"Sheet image not found: {image_path}")

    devmode_path, meta_path = _profile_paths(profile_dir)
    info = list_printers()
    meta = _load_profile_meta(meta_path)

    requested = printer_name.strip() if (printer_name and printer_name.strip()) else meta.get("preferred_printer")
    target = select_target_printer(requested, info, meta if devmode_path.is_file() else None)
    if not target:
        raise RuntimeError("No Windows printer is installed.")

    has_saved = devmode_path.is_file() and devmode_path.stat().st_size > 220 and meta.get("printer") == target
    has_override = any(v is not None for v in (media_size, media_type, quality, color))
    use_saved = has_saved and bool(meta.get("use_saved_devmode", True)) and not has_override

    prefs = _get_driver_prefs(meta)
    eff_size = (media_size or prefs["media_size"]).strip()
    eff_media = (media_type or prefs["media_type"]).strip()
    eff_qual = (quality or prefs["quality"]).strip()
    eff_color = (color or prefs["color"]).strip()
    eff_copies = max(1, min(20, int(copies if copies is not None else prefs["copies"])))

    tone = _get_tone(meta, use_saved)
    saved_devmode_arg = str(devmode_path.resolve()) if use_saved else ""
    actual_img, temp_cleanup = _prepare_print_image(Path(image_path), tone)
    jpg_arg = str(actual_img.resolve())

    ps_script = (
        _PS_DEVMODE_CS
        + "\n"
        + _PS_BUILD_BASELINE_FN
        + f"\n$targetPrinter = '{_ps_quote(target)}'\n"
        + f"$targetJpg = '{_ps_quote(jpg_arg)}'\n"
        + f"$savedBin = '{_ps_quote(saved_devmode_arg)}'\n"
        + f"$prefSize = '{_ps_quote(eff_size)}'\n"
        + f"$prefMedia = '{_ps_quote(eff_media)}'\n"
        + f"$prefQual = '{_ps_quote(eff_qual)}'\n"
        + f"$prefColor = '{_ps_quote(eff_color)}'\n"
        + f"$copies = {eff_copies}\n"
        + r"""
$doc = New-Object System.Drawing.Printing.PrintDocument
$doc.PrinterSettings.PrinterName = $targetPrinter
if (-not $doc.PrinterSettings.IsValid) {
    throw ("Invalid printer: " + $targetPrinter)
}

$devBytes = $null
$usedProfile = "manual_driver_prefs"
if ($savedBin -and (Test-Path $savedBin)) {
    $devBytes = [System.IO.File]::ReadAllBytes($savedBin)
    $usedProfile = "saved_custom_profile"
} else {
    try {
        $devBytes = Get-PhotoBaselineDevMode $targetPrinter $prefSize $prefMedia $prefQual $prefColor
    } catch {
        $devBytes = $null
        $usedProfile = "driver_default_a4"
    }
}

if ($devBytes -ne $null -and $devBytes.Length -gt 220) {
    $hDev = [Win32DevMode]::BytesToHGlobal($devBytes)
    try {
        $doc.PrinterSettings.SetHdevmode($hDev)
        $doc.DefaultPageSettings.SetHdevmode($hDev)
    } finally {
        [Win32DevMode]::GlobalFree($hDev) | Out-Null
    }
} else {
    $paperA4 = $doc.PrinterSettings.PaperSizes | Where-Object { $_.Kind -eq [System.Drawing.Printing.PaperKind]::A4 } | Select-Object -First 1
    if ($paperA4) { $doc.DefaultPageSettings.PaperSize = $paperA4 }
}

$doc.PrinterSettings.Copies = [int16]$copies
$doc.DefaultPageSettings.Margins = New-Object System.Drawing.Printing.Margins(0, 0, 0, 0)
$img = [System.Drawing.Image]::FromFile($targetJpg)
try {
    $doc.add_PrintPage({
        param($s, $e)
        $bounds = $e.PageBounds
        $hx = [float]$e.PageSettings.HardMarginX
        $hy = [float]$e.PageSettings.HardMarginY
        $e.Graphics.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
        $e.Graphics.CompositingQuality = [System.Drawing.Drawing2D.CompositingQuality]::HighQuality
        $e.Graphics.DrawImage($img, -$hx, -$hy, [float]$bounds.Width, [float]$bounds.Height)
        $e.HasMorePages = $false
    })
    $doc.Print()
} finally {
    $img.Dispose()
    $doc.Dispose()
}

@{ printer = $targetPrinter; profile_mode = $usedProfile } | ConvertTo-Json -Compress
"""
    )

    try:
        res = _run_ps(ps_script, timeout=45)
        if res.returncode != 0:
            err_detail = (res.stderr or res.stdout or "Unknown print error").strip()
            raise RuntimeError(err_detail)
    finally:
        if temp_cleanup and temp_cleanup.is_file():
            try:
                temp_cleanup.unlink()
            except OSError:
                pass

    lines = [ln.strip() for ln in (res.stdout or "").splitlines() if ln.strip()]
    if lines and lines[-1].startswith("{"):
        payload = json.loads(lines[-1])
    else:
        payload = {"printer": target, "profile_mode": "saved_custom_profile" if use_saved else "auto_photo_baseline"}
    payload["success"] = True
    copies_note = f" × {eff_copies}" if eff_copies > 1 else ""
    mode_label = (
        "Saved Custom Profile"
        if payload.get("profile_mode") == "saved_custom_profile"
        else f"{eff_media.split(':')[-1]} / {eff_qual.split(':')[-1]}{copies_note}"
    )
    payload["message"] = f"Sent directly to {payload['printer']} ({mode_label})!"
    return payload


def configure_printer_profile(
    printer_name: Optional[str] = None,
    profile_dir: Optional[Path] = None,
    timeout: int = 180,
) -> Dict[str, Any]:
    """
    Open the native printer Properties dialog ONCE (pre-seeded with saved DEVMODE or
    A4 Glossy High baseline) and save the exact binary DEVMODE (including Color Controls,
    EPSON Vivid, Brightness +15, Reverse Order) for future zero-popup printing.
    """
    if not is_interactive_desktop():
        raise RuntimeError(
            f"Server is running inside non-interactive desktop '{get_desktop_name()}', "
            "so Windows cannot display the Epson Properties dialog here. "
            "Close this server and launch 'start_app.bat' from Windows Desktop to configure "
            "Epson Properties once, or use the Auto Photo Tone boost right below."
        )

    devmode_path, meta_path = _profile_paths(profile_dir)
    devmode_path.parent.mkdir(parents=True, exist_ok=True)

    info = list_printers()
    meta = _load_profile_meta(meta_path)
    target = select_target_printer(printer_name, info, meta if devmode_path.is_file() else None)
    if not target:
        raise RuntimeError("No Windows printer is installed.")

    seed_bin = str(devmode_path.resolve()) if (devmode_path.is_file() and meta.get("printer") == target) else ""

    ps_script = (
        _PS_DEVMODE_CS
        + "\n"
        + _PS_BUILD_BASELINE_FN
        + f"\n$targetPrinter = '{_ps_quote(target)}'\n"
        + f"$seedBin = '{_ps_quote(seed_bin)}'\n"
        + f"$outBin = '{_ps_quote(str(devmode_path.resolve()))}'\n"
        + r"""
Add-Type -AssemblyName System.Windows.Forms

$seedBytes = $null
if ($seedBin -and (Test-Path $seedBin)) {
    $seedBytes = [System.IO.File]::ReadAllBytes($seedBin)
} else {
    try {
        $seedBytes = Get-PhotoBaselineDevMode $targetPrinter
    } catch {
        $seedBytes = $null
    }
}

$owner = New-Object System.Windows.Forms.Form
$owner.ShowInTaskbar = $false
$owner.FormBorderStyle = [System.Windows.Forms.FormBorderStyle]::FixedToolWindow
$owner.StartPosition = [System.Windows.Forms.FormStartPosition]::CenterScreen
$owner.Opacity = 0.0
$owner.Size = New-Object System.Drawing.Size(1, 1)
$owner.TopMost = $true
$owner.Show()
$owner.Activate()

$rc = 0
$outBytes = $null
try {
    $outBytes = [Win32DevMode]::EditWithDialog($owner.Handle, $targetPrinter, $seedBytes, [ref]$rc)
} finally {
    $owner.Close()
    $owner.Dispose()
}

if ($rc -ne 1 -or $outBytes -eq $null) {
    @{ saved = $false; cancelled = $true; printer = $targetPrinter } | ConvertTo-Json -Compress
    exit 0
}

[System.IO.File]::WriteAllBytes($outBin, $outBytes)
$summary = @{}
try {
    $summary = Read-DevModeSummary $targetPrinter $outBytes
} catch {
    $summary = @{}
}
@{ saved = $true; cancelled = $false; printer = $targetPrinter; bytes = $outBytes.Length; summary = $summary } | ConvertTo-Json -Compress
"""
    )

    res = _run_ps(ps_script, timeout=timeout, sta=True)
    if res.returncode != 0:
        err_detail = (res.stderr or res.stdout or "Could not open printer properties").strip()
        raise RuntimeError(err_detail)

    lines = [ln.strip() for ln in (res.stdout or "").splitlines() if ln.strip()]
    result = json.loads(lines[-1]) if lines and lines[-1].startswith("{") else {"saved": False}

    if result.get("saved"):
        saved_meta = dict(meta)
        saved_meta.update({
            "printer": target,
            "preferred_printer": target,
            "use_saved_devmode": True,
            "saved_at": datetime.now(timezone.utc).isoformat(),
            "devmode_bytes": result.get("bytes"),
            "summary": result.get("summary") or {},
            "tone": {"enabled": False, "brightness": 15, "contrast": 0, "saturation": 0, "vivid": True},
        })
        meta_path.write_text(json.dumps(saved_meta, indent=2), encoding="utf-8")

    result["status"] = get_printer_profile_status(profile_dir)
    return result
