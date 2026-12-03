"""
Unit tests for A4 Sheet DP Guillotine Packing Engine (1.44x1.92 in Passport & 0.70x0.93 in Stamp)
with healthy 5mm A4 border and Sheet API Endpoints.
"""

import io
import unittest
from unittest.mock import patch
from PIL import Image
from fastapi.testclient import TestClient

from pipeline.sheet_packer import (
    A4_W_PX,
    A4_H_PX,
    MARGIN_PX,
    PASSPORT_W,
    PASSPORT_H,
    STAMP_W,
    STAMP_H,
    MAX_PASSPORT_ONLY,
    MAX_STAMP_ONLY,
    calculate_capacity,
    can_add_batch,
    render_a4_sheet,
    solve_optimal_layout,
)
from pipeline.windows_printer import select_target_printer
from server import app, CURRENT_SHEET


class TestSheetPacker(unittest.TestCase):
    def setUp(self):
        CURRENT_SHEET.clear()

    def test_dimensions_and_healthy_border(self):
        self.assertEqual((PASSPORT_W, PASSPORT_H), (435, 580))  # 1.45x1.93 in @ 300 DPI
        self.assertEqual((STAMP_W, STAMP_H), (217, 290))        # 0.72x0.97 in @ 300 DPI
        self.assertEqual(MARGIN_PX, 80)                         # 6.78mm equal 4-side border

    def test_calculate_capacity_empty(self):
        cap = calculate_capacity([])
        self.assertTrue(cap["fits"])
        self.assertEqual(cap["total_passport"], 0)
        self.assertEqual(cap["total_stamp"], 0)
        self.assertEqual(cap["used_height_px"], 0)
        self.assertEqual(cap["remaining_pp_slots"], MAX_PASSPORT_ONLY)
        self.assertEqual(cap["remaining_st_slots"], MAX_STAMP_ONLY)
        self.assertEqual(MAX_PASSPORT_ONLY, 30)
        self.assertEqual(MAX_STAMP_ONLY, 120)
        self.assertEqual(cap["occupancy_pct"], 0.0)

    def test_4_passport_rotates_to_save_paper(self):
        cap = calculate_capacity([{"passport_count": 4, "stamp_count": 0}])
        self.assertTrue(cap["fits"])
        self.assertEqual(cap["used_height_px"], PASSPORT_W)  # 435 px (1.45" tall instead of 1.93")
        self.assertGreaterEqual(cap["saved_height_mm"], 12.0)
        self.assertIn("4 PP rot", cap["layout_summary"])

    def test_5_passport_stays_upright_single_row(self):
        cap = calculate_capacity([{"passport_count": 5, "stamp_count": 0}])
        self.assertTrue(cap["fits"])
        self.assertEqual(cap["used_height_px"], PASSPORT_H)  # 580 px (5 upright in 1 row)
        self.assertEqual(cap["saved_height_mm"], 0.0)
        self.assertIn("5 PP up", cap["layout_summary"])

    def test_6_passport_saves_height_with_two_rotated_rows(self):
        cap = calculate_capacity([{"passport_count": 6, "stamp_count": 0}])
        self.assertTrue(cap["fits"])
        self.assertGreaterEqual(cap["saved_height_mm"], 24.0)
        _, _, plan = solve_optimal_layout(6, 0)
        self.assertEqual(len(plan), 2)
        self.assertTrue(all(b.pp_rotated for b in plan))

    def test_mixed_4_pp_and_4_stamp_share_single_row(self):
        # 4 PP upright (580px high) + 4 ST upright (2x2 = 290+290 = 580px <= 580px) fit on ONE shelf!
        cap = calculate_capacity([{"passport_count": 4, "stamp_count": 4}])
        self.assertTrue(cap["fits"])
        self.assertEqual(cap["used_height_px"], PASSPORT_H)
        self.assertGreaterEqual(cap["saved_height_mm"], 24.0)

    def test_equal_4_side_margins_on_4_pp_strip(self):
        # 4 rotated Passports (2320px wide, GAP_PX=0) sit symmetrically at x=80..2400 (80px L & R)
        # with bottom cut line at y = 80 + 435 + 80 = 595 (80px top & bottom margins!).
        pp = Image.new("RGB", (PASSPORT_W, PASSPORT_H), (0, 100, 255))
        sheet = render_a4_sheet([{"passport_image": pp, "stamp_image": None, "passport_count": 4, "stamp_count": 0}], draw_cut_lines=True)
        # Left edge (x=79 white, x=80 outer 5px frame, x=95 25px white mat, x=115 blue photo)
        self.assertEqual(sheet.getpixel((79, 200)), (255, 255, 255))
        self.assertEqual(sheet.getpixel((80, 200)), (115, 115, 115))
        self.assertEqual(sheet.getpixel((95, 200)), (255, 255, 255))
        self.assertEqual(sheet.getpixel((115, 200)), (0, 100, 255))
        # Zero gap between touching tiles at x=80+580=660 (10px shared gray cut bar)
        self.assertEqual(sheet.getpixel((659, 200)), (115, 115, 115))
        self.assertEqual(sheet.getpixel((660, 200)), (115, 115, 115))
        # Right edge (x=2399 outer frame, x=2400 white)
        self.assertEqual(sheet.getpixel((2399, 200)), (115, 115, 115))
        self.assertEqual(sheet.getpixel((2400, 200)), (255, 255, 255))
        # Cut line at y = 80 + 435 + 80 = 595
        self.assertLess(sheet.getpixel((100, 595))[0], 200)

    def test_can_add_batch_rejection(self):
        batches = [{"passport_count": MAX_PASSPORT_ONLY, "stamp_count": 0}]
        cap = calculate_capacity(batches)
        self.assertTrue(cap["fits"])

        fits, msg, rem_cap = can_add_batch(batches, 1, 0)
        self.assertFalse(fits)
        self.assertIn("A4 Sheet Limit Exceeded", msg)
        self.assertEqual(rem_cap["remaining_pp_slots"], 0)

    def test_render_a4_sheet_mixed_and_rotated(self):
        dummy_pp = Image.new("RGB", (PASSPORT_W, PASSPORT_H), (0, 100, 255))
        dummy_st = Image.new("RGB", (STAMP_W, STAMP_H), (0, 100, 255))
        batches = [
            {
                "id": "test1",
                "label": "Person 1",
                "passport_image": dummy_pp,
                "stamp_image": dummy_st,
                "passport_count": 6,
                "stamp_count": 4,
            }
        ]
        sheet = render_a4_sheet(batches, draw_cut_lines=True)
        self.assertEqual(sheet.size, (A4_W_PX, A4_H_PX))


class TestSheetEndpoints(unittest.TestCase):
    def setUp(self):
        CURRENT_SHEET.clear()
        self.client = TestClient(app)

    def test_sheet_state_initial(self):
        resp = self.client.get("/sheet/state")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(len(data["batches"]), 0)
        self.assertEqual(data["capacity"]["total_passport"], 0)
        self.assertEqual(data["capacity"]["max_passport_only"], MAX_PASSPORT_ONLY)

    def test_sheet_add_via_upload_and_clear(self):
        dummy_pp = Image.new("RGB", (PASSPORT_W, PASSPORT_H), (0, 100, 255))
        dummy_st = Image.new("RGB", (STAMP_W, STAMP_H), (0, 100, 255))

        img = Image.new("RGB", (400, 500), (200, 200, 200))
        img_bytes = io.BytesIO()
        img.save(img_bytes, format="JPEG")
        img_bytes.seek(0)

        with patch("server.crop_both_sizes", return_value=(dummy_pp, dummy_st)):
            resp = self.client.post(
                "/sheet/add",
                data={"passport_count": 4, "stamp_count": 4, "label": "Customer A"},
                files={"file": ("test.jpg", img_bytes, "image/jpeg")},
            )
            self.assertEqual(resp.status_code, 200)
            data = resp.json()
            self.assertTrue(data["success"])
            self.assertGreater(data["state"]["capacity"]["saved_height_mm"], 23.0)
            self.assertEqual(len(CURRENT_SHEET), 1)
            self.assertEqual(CURRENT_SHEET[0]["label"], "Customer A")

            prev_resp = self.client.get("/sheet/preview")
            self.assertEqual(prev_resp.status_code, 200)
            self.assertEqual(prev_resp.headers["content-type"], "image/jpeg")

            # Check 1:1 A4 browser print view
            pv_resp = self.client.get("/sheet/print-view")
            self.assertEqual(pv_resp.status_code, 200)
            self.assertIn("210mm", pv_resp.text)
            self.assertIn("297mm", pv_resp.text)

            # Check direct /sheet/print calls PrintDocument cleanly and checks errors
            fake_printers = {
                "default": "TOSHIBA e-STUDIO2523ADSeries GDI",
                "printers": ["TOSHIBA e-STUDIO2523ADSeries GDI", "EPSON L3110 Series"],
            }
            self.assertEqual(
                select_target_printer(None, fake_printers, None),
                "EPSON L3110 Series",
            )

            with patch("pipeline.windows_printer.list_printers", return_value=fake_printers), \
                 patch("pipeline.windows_printer.subprocess.run") as mock_run:
                mock_run.return_value.returncode = 0
                mock_run.return_value.stdout = '{"printer":"EPSON L3110 Series","profile_mode":"auto_photo_baseline"}\n'
                pr_resp = self.client.post("/sheet/print")
                self.assertEqual(pr_resp.status_code, 200)
                self.assertTrue(pr_resp.json()["success"])
                self.assertEqual(pr_resp.json()["printer"], "EPSON L3110 Series")

                mock_run.return_value.returncode = 1
                mock_run.return_value.stderr = "Invalid printer"
                fail_resp = self.client.post("/sheet/print")
                self.assertEqual(fail_resp.status_code, 500)

                prof_resp = self.client.get("/sheet/printer-profile")
                self.assertEqual(prof_resp.status_code, 200)
                self.assertEqual(prof_resp.json()["target_printer"], "EPSON L3110 Series")

                with patch("pipeline.windows_printer.is_interactive_desktop", return_value=False):
                    cfg_resp = self.client.post("/sheet/printer-profile/configure")
                    self.assertEqual(cfg_resp.status_code, 400)
                    self.assertIn("start_app.bat", cfg_resp.json()["detail"])

                import tempfile
                from pathlib import Path
                with tempfile.TemporaryDirectory() as tmpdir:
                    with patch("server.settings.OUTPUT_DIR", Path(tmpdir)):
                        tone_resp = self.client.post(
                            "/sheet/printer-profile/tone",
                            data={"enabled": "true", "brightness": "15", "vivid": "true"},
                        )
                        self.assertEqual(tone_resp.status_code, 200)
                        self.assertEqual(tone_resp.json()["tone"]["brightness"], 15)

                        set_resp = self.client.post(
                            "/sheet/printer-profile/settings",
                            data={
                                "printer": "EPSON L3110 Series",
                                "media_type": "psk:PhotographicMatte",
                                "quality": "ns0000:StandardVivid",
                                "color": "psk:Monochrome",
                                "copies": "2",
                                "brightness": "10",
                                "contrast": "5",
                                "saturation": "-5",
                                "vivid": "false",
                            },
                        )
                        self.assertEqual(set_resp.status_code, 200)
                        sdata = set_resp.json()
                        self.assertEqual(sdata["driver_prefs"]["media_type"], "psk:PhotographicMatte")
                        self.assertEqual(sdata["driver_prefs"]["quality"], "ns0000:StandardVivid")
                        self.assertEqual(sdata["driver_prefs"]["copies"], 2)
                        self.assertEqual(sdata["tone"]["contrast"], 5)

                        rst_resp = self.client.post("/sheet/printer-profile/reset")
                        self.assertEqual(rst_resp.status_code, 200)
                        self.assertEqual(rst_resp.json()["driver_prefs"]["media_type"], "ns0000:EpsonPhotoPaperGlossy")
                        self.assertEqual(rst_resp.json()["driver_prefs"]["copies"], 1)

            batch_id = CURRENT_SHEET[0]["id"]
            rem_resp = self.client.post("/sheet/remove", data={"batch_id": batch_id})
            self.assertEqual(rem_resp.status_code, 200)
            self.assertEqual(len(CURRENT_SHEET), 0)

    def test_sheet_capacity_limit_rejection(self):
        dummy_pp = Image.new("RGB", (PASSPORT_W, PASSPORT_H), (0, 100, 255))
        dummy_st = Image.new("RGB", (STAMP_W, STAMP_H), (0, 100, 255))
        img_bytes = io.BytesIO()
        dummy_pp.save(img_bytes, format="JPEG")
        img_bytes.seek(0)

        with patch("server.crop_both_sizes", return_value=(dummy_pp, dummy_st)):
            resp = self.client.post(
                "/sheet/add",
                data={"passport_count": MAX_PASSPORT_ONLY, "stamp_count": 0, "label": "Max Batch"},
                files={"file": ("test.jpg", img_bytes, "image/jpeg")},
            )
            self.assertEqual(resp.status_code, 200)

            img_bytes.seek(0)
            overflow_resp = self.client.post(
                "/sheet/add",
                data={"passport_count": 1, "stamp_count": 0, "label": "Overflow"},
                files={"file": ("test.jpg", img_bytes, "image/jpeg")},
            )
            self.assertEqual(overflow_resp.status_code, 400)
            self.assertIn("A4 Sheet Limit Exceeded", overflow_resp.json()["detail"])


if __name__ == "__main__":
    unittest.main()
