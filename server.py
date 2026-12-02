from pathlib import Path
import json
import queue
import shutil
import subprocess
import threading
import uuid
from typing import Optional, Any
import requests
from dotenv import load_dotenv

load_dotenv()

from fastapi import FastAPI, File, Form, HTTPException, UploadFile, Query
from fastapi.responses import FileResponse, HTMLResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image

from config import settings
from orchestrator import process, crop_both_sizes
from pipeline import windows_printer
from pipeline.sheet_packer import (
    calculate_capacity,
    can_add_batch,
    render_a4_sheet,
    PASSPORT_W,
    PASSPORT_H,
    STAMP_W,
    STAMP_H,
)

app = FastAPI(title="Passport Photo Pipeline")

# Mount static directories
settings.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
settings.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/outputs", StaticFiles(directory=str(settings.OUTPUT_DIR)), name="outputs")
app.mount("/uploads", StaticFiles(directory=str(settings.UPLOAD_DIR)), name="uploads")

TEMPLATES_DIR = Path(__file__).parent / "templates"
INDEX_HTML = TEMPLATES_DIR / "index.html"
JOBS: dict[str, dict] = {}

# In-memory A4 Sheet Queue
CURRENT_SHEET: list[dict] = []
SHEET_OUTPUT_JPG = settings.OUTPUT_DIR / "current_a4_sheet.jpg"
SHEET_OUTPUT_PDF = settings.OUTPUT_DIR / "current_a4_sheet.pdf"


def _prepare_job_paths(file: UploadFile, bg: str, mode: str = "studio") -> tuple[str, str, str, Path, Path]:
    bg_choice = bg.lower().strip()
    if bg_choice not in ("blue", "white"):
        bg_choice = "blue"

    mode_choice = mode.lower().strip()
    if mode_choice not in ("studio", "crop_only", "classic", "comfyui"):
        mode_choice = "studio"

    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in (".jpg", ".jpeg", ".png", ".webp"):
        suffix = ".jpg"

    job_id = uuid.uuid4().hex
    upload_path = settings.UPLOAD_DIR / f"{job_id}{suffix}"
    output_path = settings.OUTPUT_DIR / f"passport_{job_id}.jpg"

    try:
        with open(upload_path, "wb") as buffer:
            shutil.copyfileobj(file.file, buffer)
    except Exception as err:
        raise HTTPException(status_code=500, detail=f"Failed to save uploaded file: {err}")

    return job_id, bg_choice, mode_choice, upload_path, output_path


def _render_current_sheet():
    """Helper to re-render and save the active A4 sheet canvas."""
    if not CURRENT_SHEET:
        if SHEET_OUTPUT_JPG.is_file():
            SHEET_OUTPUT_JPG.unlink()
        if SHEET_OUTPUT_PDF.is_file():
            SHEET_OUTPUT_PDF.unlink()
        return

    sheet_img = render_a4_sheet(CURRENT_SHEET, draw_cut_lines=True)
    sheet_img.save(SHEET_OUTPUT_JPG, dpi=(300, 300), quality=97)
    sheet_img.save(SHEET_OUTPUT_PDF, "PDF", resolution=300.0)


@app.get("/", response_class=HTMLResponse)
async def index():
    if not INDEX_HTML.is_file():
        raise HTTPException(status_code=404, detail="Index template not found")
    return HTMLResponse(content=INDEX_HTML.read_text(encoding="utf-8"))


@app.get("/fetch-image")
async def fetch_image(url: str = Query(..., description="External image URL to fetch")):
    """Bypass browser CORS when loading an image from a URL pasted by the user."""
    try:
        resp = requests.get(
            url,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"},
            timeout=15,
        )
        resp.raise_for_status()
        content_type = resp.headers.get("Content-Type", "image/jpeg")
        return Response(content=resp.content, media_type=content_type)
    except Exception as err:
        raise HTTPException(status_code=400, detail=f"Failed to fetch image from URL: {err}")


@app.post("/process/start")
def start_process_photo(
    file: UploadFile = File(...),
    bg: str = Form("blue"),
    mode: str = Form("studio"),
):
    job_id, bg_choice, mode_choice, upload_path, output_path = _prepare_job_paths(file, bg, mode)
    event_queue: queue.Queue = queue.Queue()
    JOBS[job_id] = {
        "queue": event_queue,
        "upload_path": upload_path,
        "output_path": output_path,
        "bg": bg_choice,
        "mode": mode_choice,
        "status": "running",
    }

    def worker() -> None:
        try:
            process(
                image_path=upload_path,
                output_path=output_path,
                bg=bg_choice,
                mode=mode_choice,
                on_progress=lambda pct, msg: event_queue.put(
                    {"pct": pct, "msg": msg, "status": "running"}
                ),
            )
            JOBS[job_id]["status"] = "done"
            event_queue.put({"pct": 100, "msg": "Complete!", "status": "done"})
        except Exception as err:
            JOBS[job_id]["status"] = "error"
            event_queue.put(
                {"pct": 0, "msg": f"Processing failed: {err}", "status": "error"}
            )

    threading.Thread(target=worker, daemon=True).start()
    return {"job_id": job_id}


@app.get("/process/stream/{job_id}")
def stream_process_progress(job_id: str):
    job = JOBS.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")

    event_queue: queue.Queue = job["queue"]

    def event_stream():
        while True:
            try:
                event = event_queue.get(timeout=15.0)
            except queue.Empty:
                yield ": keepalive\n\n"
                continue

            yield f"data: {json.dumps(event)}\n\n"
            if event.get("status") in ("done", "error"):
                break

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/process/result/{job_id}")
def get_process_result(job_id: str):
    job = JOBS.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    output_path: Path = job["output_path"]
    if not output_path.is_file():
        raise HTTPException(status_code=404, detail="Output file not ready")
    bg_choice = job["bg"]
    return FileResponse(
        path=output_path,
        media_type="image/jpeg",
        filename=f"passport_{bg_choice}.jpg",
    )


# ══════════════════════════════════════════════════════════════════
# A4 Sheet Staging & Guillotine Tiling Endpoints
# ══════════════════════════════════════════════════════════════════

@app.get("/sheet/state")
def get_sheet_state():
    """Return the current A4 staged sheet batches, capacity stats, and preview availability."""
    cap = calculate_capacity(CURRENT_SHEET)
    return {
        "batches": [
            {
                "id": b["id"],
                "label": b["label"],
                "passport_count": b["passport_count"],
                "stamp_count": b["stamp_count"],
                "pp_url": b.get("pp_url"),
            }
            for b in CURRENT_SHEET
        ],
        "capacity": cap,
        "has_sheet": SHEET_OUTPUT_JPG.is_file(),
        "preview_url": "/sheet/preview" if SHEET_OUTPUT_JPG.is_file() else None,
    }


@app.post("/sheet/add")
def add_to_sheet(
    job_id: Optional[str] = Form(None),
    file: Optional[UploadFile] = File(None),
    passport_count: int = Form(4),
    stamp_count: int = Form(0),
    label: str = Form(""),
    bg: str = Form("blue"),
):
    """
    Stage a person's photo onto the A4 sheet.
    Validates capacity before accepting.
    """
    if passport_count < 0 or stamp_count < 0:
        raise HTTPException(status_code=400, detail="Photo counts cannot be negative")
    if passport_count == 0 and stamp_count == 0:
        raise HTTPException(status_code=400, detail="Select at least 1 Passport or Stamp copy")

    # 1. Capacity validation
    fits, err_msg, _ = can_add_batch(CURRENT_SHEET, passport_count, stamp_count)
    if not fits:
        raise HTTPException(status_code=400, detail=err_msg)

    # 2. Acquire or generate passport & stamp crops
    batch_id = uuid.uuid4().hex[:8]
    bg_color = settings.BG_BLUE if bg == "blue" else settings.BG_WHITE

    if job_id and job_id in JOBS:
        output_path: Path = JOBS[job_id]["output_path"]
        if not output_path.is_file():
            raise HTTPException(status_code=400, detail="Processed output not found")
        passport_img = Image.open(output_path).convert("RGB")
        stamp_img = passport_img.resize((STAMP_W, STAMP_H), Image.Resampling.LANCZOS)
    elif file:
        # Direct quick crop upload (bypass Qwen)
        suffix = Path(file.filename or "").suffix.lower()
        if suffix not in (".jpg", ".jpeg", ".png", ".webp"):
            suffix = ".jpg"
        temp_path = settings.UPLOAD_DIR / f"temp_{batch_id}{suffix}"
        with open(temp_path, "wb") as buffer:
            shutil.copyfileobj(file.file, buffer)
        try:
            raw_img = Image.open(temp_path).convert("RGB")
            passport_img, stamp_img = crop_both_sizes(raw_img, bg_color=bg_color)
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Face detection / crop failed: {e}")
    else:
        raise HTTPException(status_code=400, detail="Missing processed photo or image upload")

    # Save thumbnails for UI
    thumb_path = settings.OUTPUT_DIR / f"thumb_{batch_id}.jpg"
    passport_img.save(thumb_path, quality=90)

    person_label = label.strip() or f"Person {len(CURRENT_SHEET) + 1}"

    CURRENT_SHEET.append({
        "id": batch_id,
        "label": person_label,
        "passport_image": passport_img,
        "stamp_image": stamp_img,
        "passport_count": passport_count,
        "stamp_count": stamp_count,
        "pp_url": f"/outputs/thumb_{batch_id}.jpg",
    })

    # Render A4 sheet
    _render_current_sheet()

    return {
        "success": True,
        "message": f"Added {person_label} ({passport_count} PP, {stamp_count} Stamp) to A4 sheet",
        "state": get_sheet_state(),
    }


@app.post("/sheet/remove")
def remove_from_sheet(batch_id: str = Form(...)):
    """Remove a specific batch from the A4 sheet."""
    initial_len = len(CURRENT_SHEET)
    CURRENT_SHEET[:] = [b for b in CURRENT_SHEET if b["id"] != batch_id]
    if len(CURRENT_SHEET) < initial_len:
        _render_current_sheet()
        return {"success": True, "state": get_sheet_state()}
    raise HTTPException(status_code=404, detail="Batch not found")


@app.post("/sheet/clear")
def clear_sheet():
    """Clear all batches from the A4 sheet."""
    CURRENT_SHEET.clear()
    _render_current_sheet()
    return {"success": True, "state": get_sheet_state()}


@app.get("/sheet/preview")
def get_sheet_preview():
    """Serve the rendered A4 sheet preview JPEG."""
    if not SHEET_OUTPUT_JPG.is_file():
        raise HTTPException(status_code=404, detail="No A4 sheet generated yet")
    return FileResponse(
        path=SHEET_OUTPUT_JPG,
        media_type="image/jpeg",
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
    )


@app.get("/sheet/download/jpg")
def download_sheet_jpg():
    """Download the full-res 300 DPI A4 JPEG."""
    if not SHEET_OUTPUT_JPG.is_file():
        raise HTTPException(status_code=404, detail="No A4 sheet generated yet")
    return FileResponse(
        path=SHEET_OUTPUT_JPG,
        media_type="image/jpeg",
        filename="A4_passport_sheet.jpg",
    )


@app.get("/sheet/download/pdf")
def download_sheet_pdf():
    """Download the full-res 300 DPI A4 PDF."""
    if not SHEET_OUTPUT_PDF.is_file():
        raise HTTPException(status_code=404, detail="No A4 sheet generated yet")
    return FileResponse(
        path=SHEET_OUTPUT_PDF,
        media_type="application/pdf",
        filename="A4_passport_sheet.pdf",
    )


@app.get("/sheet/print-view", response_class=HTMLResponse)
def get_sheet_print_view():
    """Return an exact 1:1 210x297mm A4 HTML page optimized for browser window.print()."""
    if not SHEET_OUTPUT_JPG.is_file():
        raise HTTPException(status_code=404, detail="No A4 sheet generated yet")
    html = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <title>Print A4 Passport Sheet</title>
  <style>
    @page { size: 210mm 297mm; margin: 0; }
    * { box-sizing: border-box; margin: 0; padding: 0; }
    html, body {
      width: 210mm;
      height: 297mm;
      background: #ffffff;
      overflow: hidden;
    }
    img {
      display: block;
      width: 210mm;
      height: 297mm;
      object-fit: contain;
    }
  </style>
</head>
<body>
  <img id="printSheetImg" src="/sheet/preview" alt="A4 Passport Sheet">
</body>
</html>"""
    return HTMLResponse(content=html, headers={"Cache-Control": "no-cache, no-store, must-revalidate"})


@app.get("/sheet/printers")
def list_printers():
    """List installed Windows printers and the current default printer."""
    return windows_printer.list_printers()


@app.get("/sheet/printer-profile")
def get_printer_profile():
    """Return active target photo printer and saved Epson DEVMODE profile status."""
    return windows_printer.get_printer_profile_status(profile_dir=settings.OUTPUT_DIR)


@app.post("/sheet/printer-profile/configure")
def configure_printer_profile(printer: Optional[str] = Form(None)):
    """Open native printer Properties once and save exact DEVMODE settings to disk."""
    if not windows_printer.is_interactive_desktop():
        raise HTTPException(
            status_code=400,
            detail=(
                f"Cannot open Windows printer popup from non-interactive desktop "
                f"('{windows_printer.get_desktop_name()}'). Double-click start_app.bat from "
                f"your Windows Desktop to configure Epson Properties once, or use the "
                f"Auto Photo Tone boost (+15 Brightness / Vivid) right in the panel."
            ),
        )
    try:
        return windows_printer.configure_printer_profile(
            printer_name=printer,
            profile_dir=settings.OUTPUT_DIR,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Printer configuration failed: {e}")


@app.post("/sheet/printer-profile/tone")
def update_print_tone(
    enabled: bool = Form(True),
    brightness: int = Form(15),
    vivid: bool = Form(True),
    contrast: int = Form(0),
    saturation: int = Form(0),
):
    """Persist glossy print brightness/contrast/saturation/vivid boost without any popup dialog."""
    return windows_printer.set_print_tone(
        enabled=enabled,
        brightness=brightness,
        vivid=vivid,
        contrast=contrast,
        saturation=saturation,
        profile_dir=settings.OUTPUT_DIR,
    )


@app.post("/sheet/printer-profile/settings")
def update_manual_print_settings(
    printer: Optional[str] = Form(None),
    media_size: Optional[str] = Form(None),
    media_type: Optional[str] = Form(None),
    quality: Optional[str] = Form(None),
    color: Optional[str] = Form(None),
    copies: Optional[int] = Form(None),
    tone_enabled: Optional[bool] = Form(None),
    brightness: Optional[int] = Form(None),
    contrast: Optional[int] = Form(None),
    saturation: Optional[int] = Form(None),
    vivid: Optional[bool] = Form(None),
):
    """Save manual printer, paper, quality, color, copies, and tone adjustments."""
    return windows_printer.save_manual_print_settings(
        printer=printer,
        media_size=media_size,
        media_type=media_type,
        quality=quality,
        color=color,
        copies=copies,
        tone_enabled=tone_enabled,
        brightness=brightness,
        contrast=contrast,
        saturation=saturation,
        vivid=vivid,
        use_saved_devmode=False,
        profile_dir=settings.OUTPUT_DIR,
    )


@app.post("/sheet/printer-profile/reset")
def reset_manual_print_settings():
    """Reset manual print settings back to A4 Glossy High Bright +15 Vivid defaults."""
    return windows_printer.reset_manual_print_settings(profile_dir=settings.OUTPUT_DIR)


@app.post("/sheet/print")
def print_sheet(
    printer: Optional[str] = Form(None),
    media_size: Optional[str] = Form(None),
    media_type: Optional[str] = Form(None),
    quality: Optional[str] = Form(None),
    color: Optional[str] = Form(None),
    copies: Optional[int] = Form(None),
):
    """
    Zero-popup Dad-Proof silent Windows A4 print using saved Epson DEVMODE profile
    or configured paper/quality/color/tone settings.
    """
    if not SHEET_OUTPUT_JPG.is_file():
        raise HTTPException(status_code=400, detail="No A4 sheet image generated yet to print")

    try:
        return windows_printer.print_image_silently(
            image_path=SHEET_OUTPUT_JPG,
            printer_name=printer,
            profile_dir=settings.OUTPUT_DIR,
            media_size=media_size,
            media_type=media_type,
            quality=quality,
            color=color,
            copies=copies,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Print failed: {e}")
