from pathlib import Path
import os

FAL_KEY        = os.getenv("FAL_KEY", "")
DPI            = 300
PASSPORT_W_PX  = 435   # 1.45 in (36.8mm) @ 300 DPI — exact 3:4 with 6.78mm equal A4 margins
PASSPORT_H_PX  = 580   # 1.93 in (49.1mm) @ 300 DPI — fits 4 landscape flush with 80px L/R/T/B borders
HEAD_TARGET_RATIO  = 0.40  # Zoomed-out balanced studio framing with full headroom & shoulders
EYE_FROM_TOP_RATIO = 0.46  # Face center at 46% from top for natural passport headroom
TILT_THRESHOLD_DEG = 8.0
BG_BLUE        = (24, 104, 183)
BG_WHITE       = (255, 255, 255)
BASE_DIR       = Path(__file__).parent
UPLOAD_DIR     = BASE_DIR / "uploads"
OUTPUT_DIR     = BASE_DIR / "outputs"

UPLOAD_DIR.mkdir(exist_ok=True)
OUTPUT_DIR.mkdir(exist_ok=True)

# settings alias so orchestrator imports work
class _Settings:
    FAL_KEY            = FAL_KEY
    DPI                = DPI
    PASSPORT_W_PX      = PASSPORT_W_PX
    PASSPORT_H_PX      = PASSPORT_H_PX
    HEAD_TARGET_RATIO  = HEAD_TARGET_RATIO
    EYE_FROM_TOP_RATIO = EYE_FROM_TOP_RATIO
    TILT_THRESHOLD_DEG = TILT_THRESHOLD_DEG
    BG_BLUE            = BG_BLUE
    BG_WHITE           = BG_WHITE
    UPLOAD_DIR         = UPLOAD_DIR
    OUTPUT_DIR         = OUTPUT_DIR

settings = _Settings()
