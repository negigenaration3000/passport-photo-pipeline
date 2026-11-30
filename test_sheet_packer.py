"""
Unit tests for A4 Sheet Guillotine Packing Engine and Sheet API Endpoints
"""

import io
import unittest
from unittest.mock import patch
from PIL import Image
from fastapi.testclient import TestClient

from pipeline.sheet_packer import (
    A4_W_PX,
    A4_H_PX,
    PASSPORT_W,
    PASSPORT_H,
    STAMP_W,
    STAMP_H,
    calculate_capacity,
    can_add_batch,
    render_a4_sheet,
)
from server import app, CURRENT_SHEET, JOBS


class TestSheetPacker(unittest.TestCase):
    def setUp(self):
        CURRENT_SHEET.clear()

    def test_calculate_capacity_empty(self):
        cap = calculate_capacity([])
        self.assertTrue(cap["fits"])
        self.assertEqual(cap["total_passport"], 0)
        self.assertEqual(cap["total_stamp"], 0)
        self.assertEqual(cap["used_height_px"], 0)
        self.assertEqual(cap["remaining_pp_slots"], 30)
        self.assertEqual(cap["remaining_st_slots"], 90)
        self.assertEqual(cap["occupancy_pct"], 0.0)

    def test_calculate_capacity_single_batch(self):
        batches = [{"passport_count": 4, "stamp_count": 2}]
        cap = calculate_capacity(batches)
        self.assertTrue(cap["fits"])
        self.assertEqual(cap["total_passport"], 4)
        self.assertEqual(cap["total_stamp"], 2)
        self.assertEqual(cap["passport_rows"], 1)
        self.assertEqual(cap["stamp_rows"], 1)
        self.assertGreater(cap["remaining_pp_slots"], 20)

    def test_can_add_batch_rejection(self):
        batches = [{"passport_count": 30, "stamp_count": 0}]
        cap = calculate_capacity(batches)
        self.assertTrue(cap["fits"])

        fits, msg, rem_cap = can_add_batch(batches, 1, 0)
        self.assertFalse(fits)
        self.assertIn("A4 Sheet Limit Exceeded", msg)
        self.assertEqual(rem_cap["remaining_pp_slots"], 0)

    def test_render_a4_sheet(self):
        dummy_pp = Image.new("RGB", (PASSPORT_W, PASSPORT_H), (0, 100, 255))
        dummy_st = Image.new("RGB", (STAMP_W, STAMP_H), (0, 100, 255))
        batches = [
            {
                "id": "test1",
                "label": "Person 1",
                "passport_image": dummy_pp,
                "stamp_image": dummy_st,
                "passport_count": 4,
                "stamp_count": 2,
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
                data={"passport_count": 4, "stamp_count": 2, "label": "Customer A"},
                files={"file": ("test.jpg", img_bytes, "image/jpeg")},
            )
            self.assertEqual(resp.status_code, 200)
            data = resp.json()
            self.assertTrue(data["success"])
            self.assertEqual(len(CURRENT_SHEET), 1)
            self.assertEqual(CURRENT_SHEET[0]["label"], "Customer A")

            # Check preview endpoint
            prev_resp = self.client.get("/sheet/preview")
            self.assertEqual(prev_resp.status_code, 200)
            self.assertEqual(prev_resp.headers["content-type"], "image/jpeg")

            # Check remove endpoint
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
            # Fill the sheet with 30 PP (max capacity)
            resp = self.client.post(
                "/sheet/add",
                data={"passport_count": 30, "stamp_count": 0, "label": "Max Batch"},
                files={"file": ("test.jpg", img_bytes, "image/jpeg")},
            )
            self.assertEqual(resp.status_code, 200)

            # Try to add 1 more PP -> should fail with 400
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
