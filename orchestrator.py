"""
Passport Photo Pipeline — Master Orchestrator
Chains all 12 steps in the validated production order.
"""

from __future__ import annotations
from dotenv import load_dotenv
load_dotenv()
import numpy as np
from pathlib import Path
from typing import Any, Callable, Optional
from PIL import Image

from config import settings
from pipeline.face_detect          import analyse
from pipeline.step01_align         import align
from pipeline.step02_denoise       import denoise
from pipeline.step03_matte         import matte
from pipeline.step04_refine        import refine
from pipeline.step05_parse         import parse
from pipeline.step06_luminance     import check as luminance_check
from pipeline.step07_equalise      import equalise
from pipeline.step08_restore       import restore
from pipeline.step09_10_frequency  import separate, blend
from pipeline.step11_crop          import crop
from pipeline.step12_tile          import tile
from pipeline.sheet_packer         import PASSPORT_W, PASSPORT_H, STAMP_W, STAMP_H

MAX_INPUT_LONG_SIDE = 1000
MIN_STUDIO_LONG_SIDE = 900


def _cap_resolution(
    image: Image.Image,
    max_long_side: int = MAX_INPUT_LONG_SIDE,
) -> Image.Image:
    """Downscale image proportionally so its long side is at most max_long_side."""
    w, h = image.size
    long_side = max(w, h)
    if long_side <= max_long_side:
        return image
    scale = max_long_side / long_side
    new_w = max(1, round(w * scale))
    new_h = max(1, round(h * scale))
    print(f"[orchestrator] Capped input resolution {w}x{h} -> {new_w}x{new_h}")
    return image.resize((new_w, new_h), Image.Resampling.LANCZOS)


def _ensure_min_resolution(
    image: Image.Image,
    min_long_side: int = MIN_STUDIO_LONG_SIDE,
) -> Image.Image:
    """Upscale tiny inputs before AI studio editing so diffusion models render crisp detail."""
    w, h = image.size
    long_side = max(w, h)
    if long_side >= min_long_side:
        return image
    scale = min_long_side / long_side
    new_w = max(1, round(w * scale))
    new_h = max(1, round(h * scale))
    print(f"[orchestrator] Upscaled tiny studio input {w}x{h} -> {new_w}x{new_h}")
    return image.resize((new_w, new_h), Image.Resampling.LANCZOS)


def _apply_camera_realism(
    image: Image.Image,
    sigma: float = 1.5,
) -> Image.Image:
    """Add subtle monochrome luminance sensor grain to eliminate synthetic AI smoothness."""
    if sigma <= 0:
        return image
    arr = np.asarray(image.convert("RGB"), dtype=np.float32)
    rng = np.random.default_rng(42)
    grain = rng.normal(0.0, sigma, size=(arr.shape[0], arr.shape[1], 1)).astype(np.float32)
    out = np.clip(arr + grain, 0, 255).astype(np.uint8)
    return Image.fromarray(out, mode="RGB")


def _studio_enhance_qwen(
    image: Image.Image,
    bg: str = "blue",
) -> Image.Image:
    """
    Enhance portrait, studio lighting, and solid background using open-weight
    Qwen-Image-Edit (fal-ai/qwen-image-edit-2511) with strict identity preservation
    and unretouched DSLR camera realism.
    """
    import io
    import requests
    import fal_client

    # Ensure small scanned thumbnails are upscaled before sending to Qwen,
    # otherwise Qwen renders at ~192px and can skip editing already-blue scans.
    studio_input = _ensure_min_resolution(image, min_long_side=MIN_STUDIO_LONG_SIDE)
    image_url = fal_client.upload_image(studio_input)
    bg_desc = (
        "pristine flat solid bright studio blue background RGB(24, 104, 183) with zero gradients or vignettes"
        if bg == "blue"
        else "pristine flat solid clean studio white background RGB(255, 255, 255) with zero gradients"
    )
    prompt = (
        "An authentic unretouched real DSLR passport photograph of this exact person, captured on an 85mm camera lens. "
        "Natural unedited skin micro-texture, subtle natural pores, fine hair detail, and authentic woven fabric texture. "
        f"Remove any scanned photo frame, paper borders, creases, dust, and faded haze, and replace the backdrop with a {bg_desc}. "
        "Strictly maintain the exact same person, exact age, natural facial asymmetry, skin tone, eye shape, and eye color, "
        "faithfully preserving all existing clothing, headwear, or jewelry as in the photo without adding or removing anything. "
        "Even natural softbox studio lighting, neutral expression."
    )
    negative_prompt = (
        "airbrushed, smooth plastic skin, porcelain skin, beauty filter, retouched skin, wax face, "
        "CGI, 3d render, digital painting, overly smooth, doll-like, fake makeup, altered age, "
        "altered identity, blurred texture, painterly clothes, scanner border, vignette"
    )

    endpoints = [
        (
            "fal-ai/qwen-image-edit-2511",
            {
                "prompt": prompt,
                "negative_prompt": negative_prompt,
                "image_urls": [image_url],
                "num_inference_steps": 30,
                "guidance_scale": 4.4,
            },
        ),
        (
            "fal-ai/qwen-image-edit-2509",
            {
                "prompt": prompt,
                "negative_prompt": negative_prompt,
                "image_urls": [image_url],
            },
        ),
        (
            "fal-ai/qwen-image-edit",
            {
                "prompt": prompt,
                "image_urls": [image_url],
            },
        ),
    ]

    last_err = None
    for endpoint, args in endpoints:
        try:
            print(f"[orchestrator] Enhancing via Qwen Image Edit ({endpoint})...")
            res = fal_client.subscribe(endpoint, arguments=args, with_logs=False)
            images = res.get("images")
            if images and images[0].get("url"):
                resp = requests.get(images[0]["url"], timeout=45)
                resp.raise_for_status()
                enhanced = Image.open(io.BytesIO(resp.content)).convert("RGB")
                return _apply_camera_realism(enhanced, sigma=1.5)
        except Exception as err:
            print(f"[orchestrator] Warning: {endpoint} failed ({err}), trying fallback...")
            last_err = err

    raise RuntimeError(f"Qwen AI studio enhancement failed on all endpoints: {last_err}")


# Backward compatibility alias
_studio_enhance_flux = _studio_enhance_qwen


def crop_both_sizes(
    image: Image.Image,
    face: Optional[Any] = None,
    bg_color: tuple = settings.BG_BLUE,
) -> tuple[Image.Image, Image.Image]:
    """
    Given an aligned or processed portrait, crop to both Passport (35x45mm)
    and Stamp (20x25mm) ICAO specifications at 300 DPI.
    """
    if face is None:
        face = analyse(np.array(image))
    if face is None:
        raise RuntimeError("Face not detected — cannot crop to ICAO spec.")

    passport = crop(image, matte=None, face=face, bg_color=bg_color, target_w=PASSPORT_W, target_h=PASSPORT_H)
    stamp = crop(image, matte=None, face=face, bg_color=bg_color, target_w=STAMP_W, target_h=STAMP_H)
    return passport, stamp


def process(
    image_path:  str | Path,
    output_path: str | Path,
    bg:          str  = "blue",     # "blue" | "white"
    enhance:     bool = True,       # set False to skip CodeFormer in classic mode
    fidelity:    float = 0.95,
    tile_output: bool = False,
    on_progress: Optional[Callable[[int, str], None]] = None,
    mode:        str  = "studio",   # "studio" (Qwen) | "crop_only" | "classic" | "comfyui"
) -> dict:
    """
    Passport photo pipeline.
    Modes:
      - "studio": Next-gen open-weight Qwen-Image-Edit via fal.ai (preserves identity, jewelry, clothing, studio lighting & solid BG).
      - "crop_only": Zero AI / Instant local ICAO face detection and crop only ($0.00 cost).
      - "classic": 12-step CV pipeline (BiRefNet + CLAHE + CodeFormer).
      - "comfyui": Local/serverless GPU backend (BiRefNet + InstantID + IC-Light).
    """
    def report(pct: int, msg: str) -> None:
        print(msg)
        if on_progress is not None:
            on_progress(pct, msg)

    bg_color = settings.BG_BLUE if bg == "blue" else settings.BG_WHITE

    # ── Cap input resolution before pipeline starts ──────────────
    raw = _cap_resolution(Image.open(image_path).convert("RGB"))

    # ══════════════════════════════════════════════════════════════
    # MODE D: Quick Crop Only (Zero AI / Fast Local Shaping & Crop)
    # ══════════════════════════════════════════════════════════════
    if mode == "crop_only":
        report(20, "[1/2] Aligning portrait & face detection...")
        aligned = align(raw)

        report(60, "[2/2] Detecting face & cropping to ICAO spec...")
        face = analyse(np.array(aligned))
        if face is None:
            raise RuntimeError("Face not detected — cannot crop to ICAO spec.")

        passport = crop(aligned, matte=None, face=face, bg_color=bg_color, target_w=PASSPORT_W, target_h=PASSPORT_H)

        if tile_output:
            report(95, "Tiling on A4...")
            out = tile(passport, output_path)
        else:
            out = Path(output_path)
            passport.save(out, dpi=(settings.DPI, settings.DPI), quality=97)

        if on_progress is not None:
            on_progress(100, "Complete!")

        meta = {
            "output":      str(out),
            "cost_usd":    0.0,
            "cost_bdt":    0.0,
            "lum_delta":   0.0,
            "tilt_deg":    getattr(face, "tilt_deg", 0.0),
            "enhanced":    False,
            "mode":        "crop_only",
            "engine":      "local_crop",
        }
        try:
            print(f"\n✅ Done → {out}")
            print(f"   Mode: Quick Crop Only (Instant / $0.00)")
        except UnicodeEncodeError:
            print(f"\n[DONE] -> {out}")
        return meta

    # ══════════════════════════════════════════════════════════════
    # MODE C: ComfyUI (BiRefNet + InstantID + IC-Light Backend)
    # ══════════════════════════════════════════════════════════════
    if mode == "comfyui":
        from pipeline.comfy_client import ComfyUIClient
        client = ComfyUIClient()

        # Check if ComfyUI is online
        if not client.is_alive():
            print(f"[orchestrator] ComfyUI instance at {client.base_url} is unreachable.")
            raise ConnectionError(
                f"ComfyUI server is not running at {client.base_url}. "
                "Start ComfyUI or set COMFYUI_URL in your .env to your GPU endpoint."
            )

        report(10, "[1/3] Aligning portrait & sending to ComfyUI...")
        aligned = align(raw)
        
        # Save temporary aligned image for upload
        temp_input = Path(settings.UPLOAD_DIR) / f"comfy_in_{Path(image_path).name}"
        aligned.save(temp_input, quality=98)

        report(25, "[2/3] Executing ComfyUI (BiRefNet + InstantID + Studio Relight)...")
        studio_img = client.generate(temp_input, bg=bg, on_progress=on_progress)

        report(85, "[3/3] Framing & cropping to ICAO spec (35x45mm @ 300 DPI)...")
        face = analyse(np.array(studio_img))
        if face is None:
            face = analyse(np.array(aligned))
        if face is None:
            raise RuntimeError("Face not detected — cannot crop to ICAO spec.")

        passport = crop(studio_img, matte=None, face=face, bg_color=bg_color, target_w=PASSPORT_W, target_h=PASSPORT_H)

        if tile_output:
            report(95, "Tiling on A4...")
            out = tile(passport, output_path)
        else:
            out = Path(output_path)
            passport.save(out, dpi=(settings.DPI, settings.DPI), quality=97)

        if on_progress is not None:
            on_progress(100, "Complete!")

        cost = 0.005  # Estimated compute cost per photo on serverless ComfyUI
        meta = {
            "output":      str(out),
            "cost_usd":    round(cost, 4),
            "cost_bdt":    round(cost * 110, 2),
            "lum_delta":   0.0,
            "tilt_deg":    getattr(face, "tilt_deg", 0.0),
            "enhanced":    True,
            "mode":        "comfyui",
        }
        try:
            print(f"\n✅ Done → {out}")
            print(f"   Mode: ComfyUI (BiRefNet + InstantID + IC-Light)")
            print(f"   Cost: ${meta['cost_usd']} (~৳{meta['cost_bdt']})")
        except UnicodeEncodeError:
            print(f"\n[DONE] -> {out}")
        return meta

    # ══════════════════════════════════════════════════════════════
    # MODE A: Qwen AI Studio (High-Fidelity Identity Preservation)
    # ══════════════════════════════════════════════════════════════
    if mode == "studio":
        # ── Step 1: Tilt alignment & detection ────────────────────
        report(15, "[1/4] Aligning portrait & face detection...")
        aligned = align(raw)

        # ── Step 2: Qwen AI Studio Enhancement ────────────────────
        report(35, "[2/4] Generating Qwen AI Studio portrait with identity preservation...")
        studio_img = _studio_enhance_qwen(aligned, bg=bg)

        # ── Step 3: Face geometry for ICAO crop ───────────────────
        report(75, "[3/4] Analysing face geometry for ICAO compliance...")
        face = analyse(np.array(studio_img))
        if face is None:
            # Fallback to analyzing aligned original face if model shifted canvas
            face = analyse(np.array(aligned))
        if face is None:
            raise RuntimeError("Face not detected — cannot crop to ICAO spec.")

        # ── Step 4: ICAO crop ─────────────────────────────────────
        report(90, "[4/4] Cropping to ICAO spec (35x45mm @ 300 DPI)...")
        passport = crop(studio_img, matte=None, face=face, bg_color=bg_color, target_w=PASSPORT_W, target_h=PASSPORT_H)

        if tile_output:
            report(95, "Tiling on A4...")
            out = tile(passport, output_path)
        else:
            out = Path(output_path)
            passport.save(out, dpi=(settings.DPI, settings.DPI), quality=97)

        if on_progress is not None:
            on_progress(100, "Complete!")

        cost = 0.03  # Qwen-Image-Edit rate (~$0.03/image)
        meta = {
            "output":      str(out),
            "cost_usd":    round(cost, 4),
            "cost_bdt":    round(cost * 110, 2),
            "lum_delta":   0.0,
            "tilt_deg":    getattr(face, "tilt_deg", 0.0),
            "enhanced":    True,
            "mode":        "studio",
            "engine":      "qwen",
        }
        try:
            print(f"\n✅ Done → {out}")
            print(f"   Mode: Qwen AI Studio (Qwen-Image-Edit)")
            print(f"   Cost: ${meta['cost_usd']} (~৳{meta['cost_bdt']})")
        except UnicodeEncodeError:
            print(f"\n[DONE] -> {out}")
            print(f"   Mode: Qwen AI Studio (Qwen-Image-Edit)")
            print(f"   Cost: ${meta['cost_usd']} (~BDT {meta['cost_bdt']})")
        return meta

    # ══════════════════════════════════════════════════════════════
    # MODE B: Classic 12-Step Computer Vision Pipeline
    # ══════════════════════════════════════════════════════════════
    # ── Step 1: Tilt correction ───────────────────────────────────
    report(5, "[1/12] Aligning...")
    aligned = align(raw)

    # ── Step 2: Conditional denoise ───────────────────────────────
    report(12, "[2/12] Denoising...")
    denoised = denoise(aligned)

    # ── Step 3: Alpha matte ───────────────────────────────────────
    report(22, "[3/12] Matting (BiRefNet)...")
    rgba_matte = matte(denoised)

    # ── Step 4: Hair edge refinement ─────────────────────────────
    report(36, "[4/12] Refining edges...")
    refined_matte = refine(rgba_matte, denoised)

    # ── Step 5: Semantic face parsing ─────────────────────────────
    report(46, "[5/12] Parsing face regions (BiSeNet)...")
    masks = parse(denoised)

    # ── Step 6: Luminance check ───────────────────────────────────
    report(56, "[6/12] Checking luminance balance...")
    lum = luminance_check(denoised, masks)

    # ── Step 7: Conditional CLAHE ─────────────────────────────────
    report(64, "[7/12] Equalising lighting...")
    equalised = equalise(denoised, masks, lum)

    # ── Steps 9 prep: capture texture before generative step ──────
    report(70, "[9/12] Separating frequencies...")
    _, high_freq = separate(equalised)

    # ── Step 8: CodeFormer restore ────────────────────────────────
    if enhance:
        report(78, "[8/12] Restoring face (CodeFormer)...")
        restored = restore(equalised, fidelity=fidelity)
    else:
        report(78, "[8/12] Skipping CodeFormer (dev mode)...")
        restored = equalised

    # ── Step 10: Texture re-blend ─────────────────────────────────
    report(90, "[10/12] Re-blending texture...")
    textured = blend(restored, high_freq)

    # ── Step 11: ICAO crop + background ──────────────────────────
    report(95, "[11/12] Cropping to ICAO spec...")
    face_analysis = align.__wrapped__(raw) if hasattr(align, "__wrapped__") else None

    # Re-run face analysis for crop geometry
    face = analyse(np.array(textured))
    if face is None:
        raise RuntimeError("Face not detected — cannot crop to ICAO spec.")

    passport = crop(textured, refined_matte, face, bg_color=bg_color, target_w=PASSPORT_W, target_h=PASSPORT_H)

    # ── Step 12: A4 tiling ────────────────────────────────────────
    if tile_output:
        report(98, "[12/12] Tiling on A4...")
        out = tile(passport, output_path)
    else:
        out = Path(output_path)
        passport.save(out, dpi=(settings.DPI, settings.DPI), quality=97)

    if on_progress is not None:
        on_progress(100, "Complete!")

    cost = 0.001 + (0.004 if enhance else 0.0)   # BiRefNet + CodeFormer
    meta = {
        "output":      str(out),
        "cost_usd":    round(cost, 4),
        "cost_bdt":    round(cost * 110, 2),
        "lum_delta":   lum["delta"],
        "tilt_deg":    getattr(face, "tilt_deg", 0.0),
        "enhanced":    enhance,
        "mode":        "classic",
    }

    try:
        print(f"\n✅ Done → {out}")
        print(f"   Mode: Classic CV")
        print(f"   Cost: ${meta['cost_usd']} (~৳{meta['cost_bdt']})")
    except UnicodeEncodeError:
        print(f"\n[DONE] -> {out}")
        print(f"   Mode: Classic CV")
        print(f"   Cost: ${meta['cost_usd']} (~BDT {meta['cost_bdt']})")
    return meta


if __name__ == "__main__":
    import sys
    process(
        image_path  = sys.argv[1] if len(sys.argv) > 1 else "uploads/test.jpg",
        output_path = sys.argv[2] if len(sys.argv) > 2 else "outputs/passport_a4.jpg",
        bg          = sys.argv[3] if len(sys.argv) > 3 else "blue",
    )
