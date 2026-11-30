"""
Multi-Photo A4 Sheet Packing Engine
Arranges mixed Passport (35x45mm) and Stamp (20x25mm) photos onto a 300 DPI A4 sheet
using optimal guillotine shelf packing with straight-cut guidelines.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any
from PIL import Image, ImageDraw

from config import settings

# A4 dimensions at 300 DPI
DPI = getattr(settings, "DPI", 300)
A4_W_PX = int(210 * DPI / 25.4)  # 2480 px
A4_H_PX = int(297 * DPI / 25.4)  # 3508 px

MARGIN_PX = int(5 * DPI / 25.4)  # 59 px (~5mm printable safe zone)
GAP_PX = int(2 * DPI / 25.4)     # 24 px (~2mm scissor cut gap)

USABLE_W = A4_W_PX - 2 * MARGIN_PX  # 2362 px
USABLE_H = A4_H_PX - 2 * MARGIN_PX  # 3390 px

# Target Photo Dimensions at 300 DPI
PASSPORT_W = int(35 * DPI / 25.4)  # 413 px (35mm)
PASSPORT_H = int(45 * DPI / 25.4)  # 531 px (45mm)

STAMP_W = int(20 * DPI / 25.4)     # 236 px (20mm)
STAMP_H = int(25 * DPI / 25.4)     # 295 px (25mm)

# Shelf / Row geometry
PASSPORT_PER_ROW = (USABLE_W + GAP_PX) // (PASSPORT_W + GAP_PX)  # 5 cols
STAMP_PER_ROW = (USABLE_W + GAP_PX) // (STAMP_W + GAP_PX)        # 9 cols

PASSPORT_ROW_H = PASSPORT_H + GAP_PX  # 555 px
STAMP_ROW_H = STAMP_H + GAP_PX        # 319 px

CUT_LINE_COLOR = (180, 180, 180)
CUT_LINE_WIDTH = 1


def calculate_capacity(batches: list[dict[str, Any]]) -> dict[str, Any]:
    """
    Calculate used and remaining shelf space on an A4 sheet for given batches.
    Each batch should have 'passport_count' and 'stamp_count'.
    """
    total_pp = sum(int(b.get("passport_count", 0)) for b in batches)
    total_st = sum(int(b.get("stamp_count", 0)) for b in batches)

    pp_rows = math.ceil(total_pp / PASSPORT_PER_ROW) if total_pp > 0 else 0
    st_rows = math.ceil(total_st / STAMP_PER_ROW) if total_st > 0 else 0

    total_used_h = (pp_rows * PASSPORT_ROW_H) + (st_rows * STAMP_ROW_H)
    fits = total_used_h <= USABLE_H
    rem_h = max(0, USABLE_H - total_used_h)

    rem_pp_rows = rem_h // PASSPORT_ROW_H
    rem_st_rows = rem_h // STAMP_ROW_H

    open_pp_in_row = (pp_rows * PASSPORT_PER_ROW - total_pp) if pp_rows > 0 else 0
    open_st_in_row = (st_rows * STAMP_PER_ROW - total_st) if st_rows > 0 else 0

    rem_pp_slots = open_pp_in_row + (rem_pp_rows * PASSPORT_PER_ROW)
    rem_st_slots = open_st_in_row + (rem_st_rows * STAMP_PER_ROW)

    occupancy_pct = min(100.0, round((total_used_h / USABLE_H) * 100, 1))

    return {
        "fits": fits,
        "total_passport": total_pp,
        "total_stamp": total_st,
        "passport_rows": pp_rows,
        "stamp_rows": st_rows,
        "used_height_px": total_used_h,
        "usable_height_px": USABLE_H,
        "occupancy_pct": occupancy_pct,
        "remaining_pp_slots": rem_pp_slots,
        "remaining_st_slots": rem_st_slots,
        "max_passport_only": (USABLE_H // PASSPORT_ROW_H) * PASSPORT_PER_ROW, # 30
        "max_stamp_only": (USABLE_H // STAMP_ROW_H) * STAMP_PER_ROW,          # 90
    }


def can_add_batch(
    existing_batches: list[dict[str, Any]],
    new_pp: int,
    new_st: int,
) -> tuple[bool, str, dict[str, Any]]:
    """
    Check if adding new_pp and new_st to existing batches fits on the A4 sheet.
    Returns (fits, message, simulated_capacity).
    """
    simulated = list(existing_batches) + [{"passport_count": new_pp, "stamp_count": new_st}]
    cap = calculate_capacity(simulated)
    current_cap = calculate_capacity(existing_batches)

    if cap["fits"]:
        return True, "Fits on sheet", cap

    # Exceeds sheet limit
    msg = (
        f"A4 Sheet Limit Exceeded! Cannot fit {new_pp} Passport & {new_st} Stamp photos. "
        f"Remaining space on this sheet: up to {current_cap['remaining_pp_slots']} Passport "
        f"or {current_cap['remaining_st_slots']} Stamp copies."
    )
    return False, msg, current_cap


def render_a4_sheet(
    batches: list[dict[str, Any]],
    draw_cut_lines: bool = True,
) -> Image.Image:
    """
    Render all batched passport and stamp photos onto a 2480x3508 A4 canvas @ 300 DPI
    with guillotine-friendly cutting guidelines.
    """
    sheet = Image.new("RGB", (A4_W_PX, A4_H_PX), (255, 255, 255))
    draw = ImageDraw.Draw(sheet)

    # Flatten photos into lists of PIL images
    passport_items: list[Image.Image] = []
    stamp_items: list[Image.Image] = []

    for b in batches:
        pp_img = b.get("passport_image")
        st_img = b.get("stamp_image")
        pp_count = int(b.get("passport_count", 0))
        st_count = int(b.get("stamp_count", 0))

        if pp_img and pp_count > 0:
            resized_pp = pp_img.resize((PASSPORT_W, PASSPORT_H), Image.Resampling.LANCZOS)
            for _ in range(pp_count):
                passport_items.append(resized_pp)

        if st_img and st_count > 0:
            resized_st = st_img.resize((STAMP_W, STAMP_H), Image.Resampling.LANCZOS)
            for _ in range(st_count):
                stamp_items.append(resized_st)

    current_y = MARGIN_PX

    # 1. Render Passport rows (5 per row)
    pp_idx = 0
    while pp_idx < len(passport_items):
        row_photos = passport_items[pp_idx : pp_idx + PASSPORT_PER_ROW]
        for col, photo in enumerate(row_photos):
            x = MARGIN_PX + col * (PASSPORT_W + GAP_PX)
            y = current_y
            sheet.paste(photo, (x, y))

            if draw_cut_lines:
                # Top cut guide
                draw.line([(x - GAP_PX // 2, y - GAP_PX // 2), (x + PASSPORT_W + GAP_PX // 2, y - GAP_PX // 2)],
                          fill=CUT_LINE_COLOR, width=CUT_LINE_WIDTH)
                # Bottom cut guide
                draw.line([(x - GAP_PX // 2, y + PASSPORT_H + GAP_PX // 2), (x + PASSPORT_W + GAP_PX // 2, y + PASSPORT_H + GAP_PX // 2)],
                          fill=CUT_LINE_COLOR, width=CUT_LINE_WIDTH)
                # Left cut guide
                draw.line([(x - GAP_PX // 2, y - GAP_PX // 2), (x - GAP_PX // 2, y + PASSPORT_H + GAP_PX // 2)],
                          fill=CUT_LINE_COLOR, width=CUT_LINE_WIDTH)
                # Right cut guide
                draw.line([(x + PASSPORT_W + GAP_PX // 2, y - GAP_PX // 2), (x + PASSPORT_W + GAP_PX // 2, y + PASSPORT_H + GAP_PX // 2)],
                          fill=CUT_LINE_COLOR, width=CUT_LINE_WIDTH)

        current_y += PASSPORT_ROW_H
        pp_idx += PASSPORT_PER_ROW

    # 2. Render Stamp rows (9 per row)
    st_idx = 0
    while st_idx < len(stamp_items):
        row_photos = stamp_items[st_idx : st_idx + STAMP_PER_ROW]
        for col, photo in enumerate(row_photos):
            x = MARGIN_PX + col * (STAMP_W + GAP_PX)
            y = current_y
            sheet.paste(photo, (x, y))

            if draw_cut_lines:
                # Top cut guide
                draw.line([(x - GAP_PX // 2, y - GAP_PX // 2), (x + STAMP_W + GAP_PX // 2, y - GAP_PX // 2)],
                          fill=CUT_LINE_COLOR, width=CUT_LINE_WIDTH)
                # Bottom cut guide
                draw.line([(x - GAP_PX // 2, y + STAMP_H + GAP_PX // 2), (x + STAMP_W + GAP_PX // 2, y + STAMP_H + GAP_PX // 2)],
                          fill=CUT_LINE_COLOR, width=CUT_LINE_WIDTH)
                # Left cut guide
                draw.line([(x - GAP_PX // 2, y - GAP_PX // 2), (x - GAP_PX // 2, y + STAMP_H + GAP_PX // 2)],
                          fill=CUT_LINE_COLOR, width=CUT_LINE_WIDTH)
                # Right cut guide
                draw.line([(x + STAMP_W + GAP_PX // 2, y - GAP_PX // 2), (x + STAMP_W + GAP_PX // 2, y + STAMP_H + GAP_PX // 2)],
                          fill=CUT_LINE_COLOR, width=CUT_LINE_WIDTH)

        current_y += STAMP_ROW_H
        st_idx += STAMP_PER_ROW

    return sheet
