import unittest
from unittest.mock import MagicMock, patch
from pathlib import Path
from PIL import Image

from orchestrator import process, _ensure_min_resolution, _studio_enhance_qwen, _apply_camera_realism
from pipeline.face_detect import FaceAnalysis


class OrchestratorStudioModeTests(unittest.TestCase):
    def test_ensure_min_resolution_upscales_small_images(self):
        tiny = Image.new("RGB", (206, 258))
        upscaled = _ensure_min_resolution(tiny, min_long_side=900)
        self.assertEqual(max(upscaled.size), 900)
        self.assertGreater(upscaled.size[0], 206)

        large = Image.new("RGB", (800, 1000))
        unchanged = _ensure_min_resolution(large, min_long_side=900)
        self.assertIs(unchanged, large)

    def test_apply_camera_realism_preserves_dimensions_and_adds_subtle_grain(self):
        flat = Image.new("RGB", (100, 100), (128, 128, 128))
        grained = _apply_camera_realism(flat, sigma=0.85)
        self.assertEqual(grained.size, (100, 100))
        self.assertNotEqual(grained.tobytes(), flat.tobytes())

    @patch("requests.get")
    @patch("fal_client.subscribe")
    @patch("fal_client.upload_image")
    def test_qwen_upscales_tiny_input_before_upload(self, mock_upload, mock_subscribe, mock_get):
        import io
        mock_upload.return_value = "https://fal.media/mock.jpg"
        mock_subscribe.return_value = {"images": [{"url": "https://fal.media/out.jpg"}]}

        buf = io.BytesIO()
        Image.new("RGB", (704, 896), (24, 104, 183)).save(buf, format="JPEG")
        mock_resp = MagicMock()
        mock_resp.content = buf.getvalue()
        mock_get.return_value = mock_resp

        tiny = Image.new("RGB", (206, 258))
        out = _studio_enhance_qwen(tiny, bg="blue")

        uploaded_img = mock_upload.call_args[0][0]
        self.assertEqual(max(uploaded_img.size), 900)
        args = mock_subscribe.call_args[1]["arguments"]
        self.assertEqual(args["guidance_scale"], 5.0)
        self.assertEqual(args["num_inference_steps"], 28)
        self.assertIn("CGI", args["negative_prompt"])
        self.assertIn("paper borders", args["prompt"])
        self.assertEqual(out.size, (704, 896))
    def setUp(self):
        self.test_img_path = Path("work/test_input.jpg")
        self.output_path = Path("work/test_output.jpg")
        img = Image.new("RGB", (300, 400), (120, 140, 160))
        img.save(self.test_img_path)

    def tearDown(self):
        if self.test_img_path.is_file():
            self.test_img_path.unlink()
        if self.output_path.is_file():
            self.output_path.unlink()

    @patch("orchestrator.analyse")
    @patch("orchestrator._studio_enhance_qwen")
    def test_studio_mode_flow(self, mock_enhance, mock_analyse):
        # Return a synthetic portrait and face detection
        mock_enhance.return_value = Image.new("RGB", (400, 500), (24, 104, 183))
        mock_analyse.return_value = FaceAnalysis(x=100, y=100, w=200, h=250, tilt_deg=0.0)

        progress_events = []
        def on_progress(pct, msg):
            progress_events.append((pct, msg))

        meta = process(
            image_path=self.test_img_path,
            output_path=self.output_path,
            bg="blue",
            mode="studio",
            on_progress=on_progress,
        )

        self.assertEqual(meta["mode"], "studio")
        self.assertEqual(meta["cost_usd"], 0.03)
        self.assertTrue(self.output_path.is_file())
        self.assertTrue(len(progress_events) >= 4)
        self.assertEqual(progress_events[-1][0], 100)

        # Verify output size is exact passport dimensions (1.45x1.93 in @ 300 DPI)
        with Image.open(self.output_path) as out_img:
            self.assertEqual(out_img.size, (435, 580))

    @patch("orchestrator.tile")
    @patch("orchestrator.analyse")
    @patch("orchestrator._studio_enhance_qwen")
    def test_studio_mode_tile(self, mock_enhance, mock_analyse, mock_tile):
        mock_enhance.return_value = Image.new("RGB", (400, 500), (24, 104, 183))
        mock_analyse.return_value = FaceAnalysis(x=100, y=100, w=200, h=250, tilt_deg=0.0)
        mock_tile.return_value = Path("work/tiled.jpg")

        meta = process(
            image_path=self.test_img_path,
            output_path="work/tiled.jpg",
            bg="white",
            mode="studio",
            tile_output=True,
        )

        self.assertEqual(Path(meta["output"]), Path("work/tiled.jpg"))
        mock_tile.assert_called_once()
