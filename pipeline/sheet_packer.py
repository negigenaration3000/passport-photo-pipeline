"""
Multi-Photo A4 Sheet Packing Engine
Arranges mixed Passport (35x45mm) and Stamp (20x25mm) photos onto a 300 DPI A4 sheet
using a Dynamic Programming guillotine shelf optimizer with 90-degree rotation and
side-by-side Passport+Stamp packing to minimize cut paper height.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import math
from typing import Any
from PIL import Image, ImageDraw, ImageOps

from config import settings

# A4 dimensions at 300 DPI
DPI = getattr(settings, "DPI", 300)
A4_W_PX = int(210 * DPI / 25.4)  # 2480 px
A4_H_PX = int(297 * DPI / 25.4)  # 3507 px

MARGIN_PX = 80  # 6.78mm healthy & equal border on all 4 sides (4*580 + 2*80 = 2480!)
GAP_PX = 0      # 0px gap: touching cards form one clean shared cut border bar

USABLE_W = A4_W_PX - 2 * MARGIN_PX  # 2320 px
USABLE_H = A4_H_PX - 2 * MARGIN_PX  # 3347 px

# Target Photo Dimensions at 300 DPI (3:4 ratio tuned for zero-gap & 6.78mm equal 4-side A4 margins)
PASSPORT_W = getattr(settings, "PASSPORT_W_PX", 435)  # 435 px (1.45 in / 36.8mm)
PASSPORT_H = getattr(settings, "PASSPORT_H_PX", 580)  # 580 px (1.93 in / 49.1mm)

STAMP_W = 217     # 217 px (0.72 in / 18.4mm)
STAMP_H = 290     # 290 px (0.97 in / 24.6mm) -> 2*290 = 580 px & 8*290 = 2320 px exact!

# Standard upright row geometry (used for baseline comparison)
PASSPORT_PER_ROW = (USABLE_W + GAP_PX) // (PASSPORT_W + GAP_PX)  # 5 cols
STAMP_PER_ROW = (USABLE_W + GAP_PX) // (STAMP_W + GAP_PX)        # 10 cols

PASSPORT_ROW_H = PASSPORT_H + GAP_PX  # 580 px
STAMP_ROW_H = STAMP_H + GAP_PX        # 290 px

CUT_LINE_COLOR = (115, 115, 115)
MASTER_CUT_COLOR = (105, 105, 105)
CUT_LINE_WIDTH = 5       # 5px edge per tile -> 10px (0.85mm) shared cut bar between touching cards
STAMP_BORDER_WIDTH = 4   # 4px edge per stamp -> 8px (0.68mm) shared cut bar between touching cards

# Per-photo big white mat inside each framed card
PASSPORT_INNER_BORDER_PX = 25  # 25px white mat + 5px frame = 30px (2.54mm) defined border per side
STAMP_INNER_BORDER_PX = 12     # 12px white mat + 4px frame = 16px (1.35mm) defined border per side


@dataclass(frozen=True)
class _BandTemplate:
    height_px: int
    pp_count: int
    pp_rotated: bool
    st_count: int
    st_rotated: bool
    st_rows: int
    st_cols: int
    desc: str

    @property
    def rotated_items(self) -> int:
        return (self.pp_count if self.pp_rotated else 0) + (self.st_count if self.st_rotated else 0)


def _max_cols(width_px: int, item_w: int) -> int:
    if width_px < item_w:
        return 0
    return (width_px + GAP_PX) // (item_w + GAP_PX)


def _max_rows(height_px: int, item_h: int) -> int:
    if height_px < item_h:
        return 0
    return (height_px + GAP_PX) // (item_h + GAP_PX)


def _used_width(count: int, item_w: int) -> int:
    if count <= 0:
        return 0
    return count * item_w + (count - 1) * GAP_PX


def _build_band_templates() -> tuple[_BandTemplate, ...]:
    """Enumerate all valid horizontal guillotine shelf templates (pure and mixed)."""
    templates: list[_BandTemplate] = []

    # 1. Rotated Passport shelves (45w x 35h -> 531x413 px, max 4 cols, height = 413 px)
    max_pp_rot = _max_cols(USABLE_W, PASSPORT_H)
    for k in range(1, max_pp_rot + 1):
        templates.append(_BandTemplate(
            height_px=PASSPORT_W,
            pp_count=k,
            pp_rotated=True,
            st_count=0,
            st_rotated=False,
            st_rows=0,
            st_cols=0,
            desc=f"{k} PP rot",
        ))
        rem_w = USABLE_W - _used_width(k, PASSPORT_H) - GAP_PX
        # Side Stamps inside remaining width x 413 px height (only 1 row of stamps fits vertically)
        st_up = _max_cols(rem_w, STAMP_W)
        if st_up > 0:
            templates.append(_BandTemplate(
                height_px=PASSPORT_W,
                pp_count=k,
                pp_rotated=True,
                st_count=st_up,
                st_rotated=False,
                st_rows=1,
                st_cols=st_up,
                desc=f"{k} PP rot + {st_up} ST up",
            ))

    # 2. Upright Passport shelves (35w x 45h -> 413x531 px, max 5 cols, height = 531 px)
    max_pp_up = _max_cols(USABLE_W, PASSPORT_W)
    for k in range(1, max_pp_up + 1):
        templates.append(_BandTemplate(
            height_px=PASSPORT_H,
            pp_count=k,
            pp_rotated=False,
            st_count=0,
            st_rotated=False,
            st_rows=0,
            st_cols=0,
            desc=f"{k} PP up",
        ))
        rem_w = USABLE_W - _used_width(k, PASSPORT_W) - GAP_PX
        # Side upright Stamps (up to _max_rows(PASSPORT_H, STAMP_H) rows, e.g. 2 rows in 600px)
        st_up_cols = _max_cols(rem_w, STAMP_W)
        st_up_rows = _max_rows(PASSPORT_H, STAMP_H)
        st_up = st_up_cols * st_up_rows
        if st_up > 0:
            templates.append(_BandTemplate(
                height_px=PASSPORT_H,
                pp_count=k,
                pp_rotated=False,
                st_count=st_up,
                st_rotated=False,
                st_rows=st_up_rows,
                st_cols=st_up_cols,
                desc=f"{k} PP up + {st_up} ST up",
            ))
        # Side rotated Stamps (in case rotated stamps pack even more columns)
        st_rot_cols = _max_cols(rem_w, STAMP_H)
        st_rot_rows = _max_rows(PASSPORT_H, STAMP_W)
        if st_rot_cols > 0 and st_rot_rows >= 2:
            total_side_st = st_rot_cols * st_rot_rows
            if total_side_st > st_up:
                templates.append(_BandTemplate(
                    height_px=PASSPORT_H,
                    pp_count=k,
                    pp_rotated=False,
                    st_count=total_side_st,
                    st_rotated=True,
                    st_rows=st_rot_rows,
                    st_cols=st_rot_cols,
                    desc=f"{k} PP up + {total_side_st} ST rot",
                ))

    # 3. Pure Rotated Stamp shelves (25w x 20h -> 295x236 px, max 7 cols, height = 236 px)
    max_st_rot = _max_cols(USABLE_W, STAMP_H)
    for s in range(1, max_st_rot + 1):
        templates.append(_BandTemplate(
            height_px=STAMP_W,
            pp_count=0,
            pp_rotated=False,
            st_count=s,
            st_rotated=True,
            st_rows=1,
            st_cols=s,
            desc=f"{s} ST rot",
        ))

    # 4. Pure Upright Stamp shelves (20w x 25h -> 236x295 px, max 9 cols, height = 295 px)
    max_st_up = _max_cols(USABLE_W, STAMP_W)
    for s in range(1, max_st_up + 1):
        templates.append(_BandTemplate(
            height_px=STAMP_H,
            pp_count=0,
            pp_rotated=False,
            st_count=s,
            st_rotated=False,
            st_rows=1,
            st_cols=s,
            desc=f"{s} ST up",
        ))

    return tuple(templates)


_BAND_TEMPLATES = _build_band_templates()
_INF_COST = (10**9, 10**9, 10**9, 10**9)


@lru_cache(maxsize=8192)
def _dp_solve(need_pp: int, need_st: int) -> tuple[tuple[int, int, int, int], tuple[_BandTemplate, ...]]:
    """
    Minimum-height DP over remaining (need_pp, need_st).
    Cost tuple: (total_height_px, num_shelves, rotated_items, wasted_slots).
    """
    if need_pp <= 0 and need_st <= 0:
        return (0, 0, 0, 0), ()

    best_cost = _INF_COST
    best_plan: tuple[_BandTemplate, ...] = ()

    for band in _BAND_TEMPLATES:
        take_pp = min(need_pp, band.pp_count)
        take_st = min(need_st, band.st_count)
        if take_pp == 0 and take_st == 0:
            continue

        rem_pp = need_pp - take_pp
        rem_st = need_st - take_st
        sub_cost, sub_plan = _dp_solve(rem_pp, rem_st)
        if sub_cost[0] >= 10**9:
            continue

        sub_h, sub_shelves, sub_rot, sub_waste = sub_cost
        total_h = band.height_px + (GAP_PX + sub_h if sub_h > 0 else 0)
        if total_h > USABLE_H:
            continue

        waste = (band.pp_count - take_pp) + (band.st_count - take_st)
        cand_cost = (
            total_h,
            1 + sub_shelves,
            band.rotated_items + sub_rot,
            waste + sub_waste,
        )
        if cand_cost < best_cost:
            best_cost = cand_cost
            best_plan = (band,) + sub_plan

    return best_cost, best_plan


def solve_optimal_layout(total_pp: int, total_st: int) -> tuple[bool, int, list[_BandTemplate]]:
    """
    Solve the minimum-height guillotine shelf layout on A4 for (total_pp, total_st).
    Returns (fits, used_height_px, ordered_bands).
    """
    if total_pp <= 0 and total_st <= 0:
        return True, 0, []

    # Fast physical area bound so absurd batch counts return immediately
    min_area = total_pp * (PASSPORT_W * PASSPORT_H) + total_st * (STAMP_W * STAMP_H)
    if min_area > USABLE_W * USABLE_H:
        return False, 10**9, []

    cost, plan = _dp_solve(total_pp, total_st)
    if cost[0] > USABLE_H:
        return False, cost[0], []

    # Order shelves cleanly from top: Passport/tallest shelves first, pure Stamp shelves below
    ordered = sorted(
        plan,
        key=lambda b: (0 if b.pp_count > 0 else 1, -b.height_px, -b.pp_count),
    )
    return True, cost[0], ordered


def _naive_height_px(total_pp: int, total_st: int) -> int:
    pp_rows = math.ceil(total_pp / PASSPORT_PER_ROW) if total_pp > 0 else 0
    st_rows = math.ceil(total_st / STAMP_PER_ROW) if total_st > 0 else 0
    h = 0
    if pp_rows > 0:
        h += pp_rows * PASSPORT_H + (pp_rows - 1) * GAP_PX
    if st_rows > 0:
        h += (GAP_PX if h > 0 else 0) + st_rows * STAMP_H + (st_rows - 1) * GAP_PX
    return h


def _max_additional(base_pp: int, base_st: int, add_passport: bool, upper_bound: int) -> int:
    """Binary search maximum extra Passport or Stamp copies that fit alongside base counts."""
    lo, hi = 0, upper_bound
    while lo < hi:
        mid = (lo + hi + 1) // 2
        p = base_pp + (mid if add_passport else 0)
        s = base_st + (0 if add_passport else mid)
        fits, _, _ = solve_optimal_layout(p, s)
        if fits:
            lo = mid
        else:
            hi = mid - 1
    return lo


MAX_PASSPORT_ONLY = _max_additional(0, 0, add_passport=True, upper_bound=40)
MAX_STAMP_ONLY = _max_additional(0, 0, add_passport=False, upper_bound=120)


def calculate_capacity(batches: list[dict[str, Any]]) -> dict[str, Any]:
    """
    Calculate optimal guillotine height, paper savings, and remaining capacity
    on an A4 sheet for the given customer batches.
    """
    total_pp = sum(int(b.get("passport_count", 0)) for b in batches)
    total_st = sum(int(b.get("stamp_count", 0)) for b in batches)

    fits, total_used_h, plan = solve_optimal_layout(total_pp, total_st)
    if not fits:
        total_used_h = USABLE_H + 1

    pp_shelves = sum(1 for b in plan if b.pp_count > 0)
    st_only_shelves = sum(1 for b in plan if b.pp_count == 0 and b.st_count > 0)

    rem_pp_slots = _max_additional(total_pp, total_st, add_passport=True, upper_bound=MAX_PASSPORT_ONLY) if fits else 0
    rem_st_slots = _max_additional(total_pp, total_st, add_passport=False, upper_bound=MAX_STAMP_ONLY) if fits else 0

    occupancy_pct = min(100.0, round((total_used_h / USABLE_H) * 100, 1)) if fits else 100.0

    naive_h = _naive_height_px(total_pp, total_st)
    used_height_mm = round(total_used_h * 25.4 / DPI, 1) if total_used_h > 0 else 0.0
    paper_cut_mm = round((total_used_h + 2 * MARGIN_PX) * 25.4 / DPI, 1) if total_used_h > 0 else 0.0
    saved_height_mm = round(max(0, naive_h - total_used_h) * 25.4 / DPI, 1) if fits else 0.0
    layout_summary = " | ".join(b.desc for b in plan) if plan else "Empty"

    return {
        "fits": fits,
        "total_passport": total_pp,
        "total_stamp": total_st,
        "passport_rows": pp_shelves,
        "stamp_rows": st_only_shelves,
        "used_height_px": total_used_h if fits else USABLE_H,
        "usable_height_px": USABLE_H,
        "used_height_mm": used_height_mm,
        "paper_cut_mm": paper_cut_mm,
        "saved_height_mm": saved_height_mm,
        "layout_summary": layout_summary,
        "occupancy_pct": occupancy_pct,
        "remaining_pp_slots": rem_pp_slots,
        "remaining_st_slots": rem_st_slots,
        "max_passport_only": MAX_PASSPORT_ONLY,
        "max_stamp_only": MAX_STAMP_ONLY,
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

    msg = (
        f"A4 Sheet Limit Exceeded! Cannot fit {new_pp} Passport & {new_st} Stamp photos. "
        f"Remaining space on this sheet: up to {current_cap['remaining_pp_slots']} Passport "
        f"or {current_cap['remaining_st_slots']} Stamp copies."
    )
    return False, msg, current_cap


def _make_bordered_tile(
    photo: Image.Image,
    cell_w: int,
    cell_h: int,
    inner_white_px: int,
    outline_w: int,
    draw_outline: bool = True,
) -> Image.Image:
    """Create a framed photo tile with a wide crisp white mat and defined outer border."""
    tile = Image.new("RGB", (cell_w, cell_h), (255, 255, 255))
    inset = inner_white_px + (outline_w if draw_outline else 0)
    inner_w = max(1, cell_w - 2 * inset)
    inner_h = max(1, cell_h - 2 * inset)

    fitted = ImageOps.fit(
        photo.convert("RGB"),
        (inner_w, inner_h),
        method=Image.Resampling.LANCZOS,
        centering=(0.5, 0.5),
    )
    tile.paste(fitted, (inset, inset))

    if draw_outline and outline_w > 0:
        tile_draw = ImageDraw.Draw(tile)
        tile_draw.rectangle(
            [0, 0, cell_w - 1, cell_h - 1],
            outline=CUT_LINE_COLOR,
            width=outline_w,
        )
    return tile


def render_a4_sheet(
    batches: list[dict[str, Any]],
    draw_cut_lines: bool = True,
) -> Image.Image:
    """
    Render all batched passport and stamp photos onto a 2480x3507 A4 canvas @ 300 DPI
    using the DP guillotine layout with 90-degree rotated shelves and defined borders.
    """
    sheet = Image.new("RGB", (A4_W_PX, A4_H_PX), (255, 255, 255))
    draw = ImageDraw.Draw(sheet)

    # Flatten photos preserving customer batch order
    passport_items: list[Image.Image] = []
    stamp_items: list[Image.Image] = []

    for b in batches:
        pp_img = b.get("passport_image")
        st_img = b.get("stamp_image")
        pp_count = int(b.get("passport_count", 0))
        st_count = int(b.get("stamp_count", 0))

        if pp_img and pp_count > 0:
            tiled_pp = _make_bordered_tile(
                pp_img,
                PASSPORT_W,
                PASSPORT_H,
                PASSPORT_INNER_BORDER_PX,
                CUT_LINE_WIDTH,
                draw_outline=draw_cut_lines,
            )
            for _ in range(pp_count):
                passport_items.append(tiled_pp)

        if st_img and st_count > 0:
            tiled_st = _make_bordered_tile(
                st_img,
                STAMP_W,
                STAMP_H,
                STAMP_INNER_BORDER_PX,
                STAMP_BORDER_WIDTH,
                draw_outline=draw_cut_lines,
            )
            for _ in range(st_count):
                stamp_items.append(tiled_st)

    fits, _, plan = solve_optimal_layout(len(passport_items), len(stamp_items))
    if not fits or not plan:
        return sheet

    # Compute actual max content width across shelves so the entire block sits centered
    # with equal left & right margins (and >= 72px on all 4 sides).
    rem_pp = len(passport_items)
    rem_st = len(stamp_items)
    max_row_w = 0
    for band in plan:
        take_pp = min(band.pp_count, rem_pp)
        take_st = min(band.st_count, rem_st)
        pp_cw = PASSPORT_H if band.pp_rotated else PASSPORT_W
        st_cw = STAMP_H if band.st_rotated else STAMP_W
        pp_w_used = _used_width(take_pp, pp_cw)
        st_cols_used = min(band.st_cols, take_st) if take_st > 0 else 0
        st_w_used = _used_width(st_cols_used, st_cw)
        if pp_w_used > 0 and st_w_used > 0:
            row_w = pp_w_used + GAP_PX + st_w_used
        else:
            row_w = pp_w_used + st_w_used
        max_row_w = max(max_row_w, row_w)
        rem_pp -= take_pp
        rem_st -= take_st

    base_x = max(MARGIN_PX, (A4_W_PX - max_row_w) // 2)

    pp_idx = 0
    st_idx = 0
    current_y = MARGIN_PX

    for band in plan:
        # 1. Place Passport block on the left of this horizontal shelf
        pp_placed = 0
        pp_cell_w = PASSPORT_H if band.pp_rotated else PASSPORT_W
        pp_cell_h = PASSPORT_W if band.pp_rotated else PASSPORT_H

        while pp_placed < band.pp_count and pp_idx < len(passport_items):
            photo = passport_items[pp_idx]
            if band.pp_rotated:
                photo = photo.rotate(90, expand=True)
            x = base_x + pp_placed * (pp_cell_w + GAP_PX)
            y = current_y
            sheet.paste(photo, (x, y))
            pp_placed += 1
            pp_idx += 1

        # 2. Place Stamp block (either pure row or right-hand side alongside Passports)
        if band.st_count > 0 and st_idx < len(stamp_items):
            st_start_x = (
                base_x + _used_width(pp_placed, pp_cell_w) + GAP_PX
                if pp_placed > 0
                else base_x
            )
            st_cell_w = STAMP_H if band.st_rotated else STAMP_W
            st_cell_h = STAMP_W if band.st_rotated else STAMP_H

            # Vertical guillotine divider between Passport zone and Stamp zone
            if draw_cut_lines and pp_placed > 0:
                div_x = st_start_x - GAP_PX // 2
                draw.line(
                    [(div_x, current_y), (div_x, current_y + band.height_px - 1)],
                    fill=MASTER_CUT_COLOR,
                    width=2,
                )

            st_placed = 0
            for r in range(max(1, band.st_rows)):
                for c in range(max(1, band.st_cols)):
                    if st_placed >= band.st_count or st_idx >= len(stamp_items):
                        break
                    photo = stamp_items[st_idx]
                    if band.st_rotated:
                        photo = photo.rotate(90, expand=True)
                    x = st_start_x + c * (st_cell_w + GAP_PX)
                    y = current_y + r * (st_cell_h + GAP_PX)
                    sheet.paste(photo, (x, y))
                    st_placed += 1
                    st_idx += 1

        current_y += band.height_px + GAP_PX

    # Draw full-width master horizontal guillotine cut line keeping an equal MARGIN_PX
    # bottom border matching the top, left, and right edges of the cut strip.
    if draw_cut_lines and current_y > MARGIN_PX:
        last_photo_bottom = current_y - GAP_PX
        cut_y = min(A4_H_PX - 2, last_photo_bottom + MARGIN_PX)
        if cut_y < A4_H_PX - 4:
            draw.line([(0, cut_y), (A4_W_PX, cut_y)], fill=MASTER_CUT_COLOR, width=2)

    return sheet
