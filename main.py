import argparse
import base64
import binascii
import json
import ssl
import threading
import time
import urllib.request
from datetime import datetime, timezone
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

try:
    import cv2
except ImportError:
    cv2 = None

try:
    import numpy as np
except ImportError:
    np = None

try:
    from huggingface_hub import snapshot_download
except ImportError:
    snapshot_download = None

try:
    import zxingcpp
except ImportError:
    zxingcpp = None


BASE_DIR = Path(__file__).resolve().parent
HOST = "0.0.0.0"
PORT = 8000
PUBLIC_HOST = "20.0.0.37"
HTTPS_ENABLED = True
CERT_FILE = BASE_DIR / "cert.pem"
KEY_FILE = BASE_DIR / "key.pem"
MODEL_REPO = "opencv/qrcode_wechatqrcode"
MODEL_FILES = (
    "detect_2021nov.prototxt",
    "detect_2021nov.caffemodel",
    "sr_2021nov.prototxt",
    "sr_2021nov.caffemodel",
)
QREADER_FALLBACK_ENABLED = True
QREADER_SERVICE_URL = ""
QREADER_TIMEOUT_MS = 1200
QREADER_MIN_INTERVAL_MS = 1200

QR_SCANNER = None


class WeChatQRScanner:
    def __init__(
        self,
        repo_id: str,
        qreader_fallback_enabled: bool,
        qreader_service_url: str,
        qreader_timeout_ms: int,
        qreader_min_interval_ms: int,
    ):
        self.repo_id = repo_id
        self._model = None
        self._classic_detector = (
            cv2.QRCodeDetector()
            if cv2 is not None and hasattr(cv2, "QRCodeDetector")
            else None
        )
        self._lock = threading.Lock()
        self._last_warn_at = 0.0
        self._warn_interval_sec = 8.0
        self._qreader_fallback_enabled = qreader_fallback_enabled
        self._qreader_service_url = qreader_service_url.strip()
        self._qreader_timeout_sec = max(0.1, qreader_timeout_ms / 1000.0)
        self._qreader_min_interval_sec = max(0.0, qreader_min_interval_ms / 1000.0)
        self._last_qreader_call_at = 0.0
        self._last_qreader_warn_at = 0.0
        self._last_qreader_status = "disabled"
        self._last_decoder = "none"
        self._last_presence_candidate = None
        self._miss_streak = 0
        self._last_heavy_scan_at = 0.0
        self._heavy_scan_interval_sec = 1.8
        self._heavy_scan_after_misses = 2
        self._heavy_scan_every_n_misses = 4
        self._qreader_after_misses = 3
        self._presence_gate_enabled = True
        self._presence_gate_bypass_every_n_misses = 6
        self._presence_gate_max_side = 640

    def ensure_ready(self):
        if self._model is not None:
            return

        with self._lock:
            if self._model is not None:
                return

            missing_deps = []
            if cv2 is None:
                missing_deps.append("opencv-contrib-python")
            if np is None:
                missing_deps.append("numpy")
            if snapshot_download is None:
                missing_deps.append("huggingface_hub")
            if missing_deps:
                raise RuntimeError(f"Missing dependencies: {', '.join(missing_deps)}")

            model_dir = Path(
                snapshot_download(repo_id=self.repo_id, allow_patterns=list(MODEL_FILES))
            )
            detector_proto, detector_model, sr_proto, sr_model = (
                model_dir / MODEL_FILES[0],
                model_dir / MODEL_FILES[1],
                model_dir / MODEL_FILES[2],
                model_dir / MODEL_FILES[3],
            )

            missing_files = [
                str(path)
                for path in (detector_proto, detector_model, sr_proto, sr_model)
                if not path.exists()
            ]
            if missing_files:
                raise RuntimeError(
                    "Missing model files after download: " + ", ".join(missing_files)
                )

            if hasattr(cv2, "wechat_qrcode") and hasattr(cv2.wechat_qrcode, "WeChatQRCode"):
                self._model = cv2.wechat_qrcode.WeChatQRCode(
                    str(detector_proto),
                    str(detector_model),
                    str(sr_proto),
                    str(sr_model),
                )
            elif hasattr(cv2, "wechat_qrcode_WeChatQRCode"):
                self._model = cv2.wechat_qrcode_WeChatQRCode(
                    str(detector_proto),
                    str(detector_model),
                    str(sr_proto),
                    str(sr_model),
                )
            else:
                raise RuntimeError(
                    "Installed OpenCV does not include WeChat QR API. "
                    "Install opencv-contrib-python >= 4.10.0."
                )
            self._classic_detector = cv2.QRCodeDetector()

    @staticmethod
    def _normalize_decoded_values(model_output: Any) -> list[str]:
        if model_output is None:
            return []

        candidate = model_output[0] if isinstance(model_output, tuple) else model_output
        if hasattr(candidate, "tolist"):
            candidate = candidate.tolist()

        if isinstance(candidate, str):
            values = [candidate]
        elif isinstance(candidate, (list, tuple)):
            values = candidate
        else:
            values = []

        return [value.strip() for value in values if isinstance(value, str) and value.strip()]

    @staticmethod
    def _resize_image(image_bgr, fx: float, fy: float):
        interpolation = cv2.INTER_LINEAR if fx >= 1.0 and fy >= 1.0 else cv2.INTER_AREA
        return cv2.resize(image_bgr, dsize=None, fx=fx, fy=fy, interpolation=interpolation)

    @staticmethod
    def _ensure_bgr(image_any):
        if image_any is None:
            return None
        if image_any.ndim == 2:
            return cv2.cvtColor(image_any, cv2.COLOR_GRAY2BGR)
        return image_any

    def _remove_long_lines(self, image_bgr):
        gray = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY)
        blurred = cv2.GaussianBlur(gray, (3, 3), 0)
        edges = cv2.Canny(blurred, 50, 150)

        height, width = gray.shape[:2]
        min_len = max(30, int(round(min(height, width) * 0.10)))
        lines = cv2.HoughLinesP(
            edges,
            rho=1,
            theta=np.pi / 180,
            threshold=45,
            minLineLength=min_len,
            maxLineGap=12,
        )
        if lines is None:
            return []

        mask = np.zeros_like(gray)
        line_count = 0
        for line in lines[:150]:
            x1, y1, x2, y2 = line[0]
            if np.hypot(float(x2 - x1), float(y2 - y1)) < min_len:
                continue
            cv2.line(mask, (x1, y1), (x2, y2), 255, 3, cv2.LINE_AA)
            line_count += 1

        if line_count == 0:
            return []

        erased = image_bgr.copy()
        erased[mask > 0] = 255
        inpainted = cv2.inpaint(image_bgr, mask, 3, cv2.INPAINT_TELEA)
        return [erased, inpainted]

    def _build_fast_variants(self, image_bgr) -> list[Any]:
        variants = []

        def push_variant(candidate):
            candidate_bgr = self._ensure_bgr(candidate)
            if candidate_bgr is None:
                return
            variants.append(np.ascontiguousarray(candidate_bgr))

        push_variant(image_bgr)
        height, width = image_bgr.shape[:2]
        min_side = min(height, width)
        max_side = max(height, width)

        if min_side < 520:
            scale_up = max(1.35, 520.0 / float(min_side))
            push_variant(self._resize_image(image_bgr, scale_up, scale_up))
        if min_side < 280:
            scale_up_strong = max(1.9, 560.0 / float(min_side))
            push_variant(self._resize_image(image_bgr, scale_up_strong, scale_up_strong))

        crop_h = int(round(height * 0.82))
        crop_w = int(round(width * 0.82))
        y1 = max(0, (height - crop_h) // 2)
        x1 = max(0, (width - crop_w) // 2)
        crop = image_bgr[y1 : y1 + crop_h, x1 : x1 + crop_w]
        push_variant(crop)
        crop_min_side = min(crop_h, crop_w)
        if crop_min_side < 640:
            crop_scale = 640.0 / float(max(1, crop_min_side))
            push_variant(self._resize_image(crop, crop_scale, crop_scale))

        if max_side > 1600:
            scale_down = 1600.0 / float(max_side)
            push_variant(self._resize_image(image_bgr, scale_down, scale_down))
        return variants

    def _build_heavy_variants(self, image_bgr) -> list[Any]:
        variants = []

        def push_variant(candidate):
            candidate_bgr = self._ensure_bgr(candidate)
            if candidate_bgr is None:
                return
            variants.append(np.ascontiguousarray(candidate_bgr))

        for fast_variant in self._build_fast_variants(image_bgr):
            push_variant(fast_variant)

        height, width = image_bgr.shape[:2]
        min_side = min(height, width)
        border = max(16, int(round(min(height, width) * 0.08)))
        padded = cv2.copyMakeBorder(
            image_bgr,
            top=border,
            bottom=border,
            left=border,
            right=border,
            borderType=cv2.BORDER_REPLICATE,
        )
        push_variant(padded)
        push_variant(cv2.flip(image_bgr, 1))

        gray = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY)
        clahe = cv2.createCLAHE(clipLimit=2.2, tileGridSize=(8, 8)).apply(gray)
        push_variant(clahe)

        otsu_val, otsu = cv2.threshold(clahe, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        push_variant(otsu)
        push_variant(cv2.bitwise_not(otsu))

        # Lower the threshold sensitivity slightly to recover broken modules.
        _, otsu_soft = cv2.threshold(
            clahe,
            max(0, int(otsu_val) - 12),
            255,
            cv2.THRESH_BINARY,
        )
        push_variant(otsu_soft)

        adaptive = cv2.adaptiveThreshold(
            clahe,
            255,
            cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
            cv2.THRESH_BINARY,
            31,
            3,
        )
        push_variant(adaptive)

        kernel = np.array([[0, -1, 0], [-1, 5.5, -1], [0, -1, 0]], dtype=np.float32)
        sharpened = cv2.filter2D(image_bgr, -1, kernel)
        push_variant(sharpened)

        denoised = cv2.fastNlMeansDenoisingColored(image_bgr, None, 5, 5, 7, 21)
        push_variant(denoised)

        line_cleaned_variants = self._remove_long_lines(image_bgr)
        for candidate in line_cleaned_variants:
            push_variant(candidate)
        return variants

    def _run_model_once(self, image_bgr) -> list[str]:
        if self._model is None:
            self.ensure_ready()
        if hasattr(self._model, "detectAndDecode"):
            model_output = self._model.detectAndDecode(image_bgr)
        elif hasattr(self._model, "infer"):
            model_output = self._model.infer(image_bgr)
        else:
            raise RuntimeError("WeChat QR model does not expose a known infer method.")
        return self._normalize_decoded_values(model_output)

    def _run_classic_detector_once(self, image_bgr) -> list[str]:
        if self._classic_detector is None and cv2 is not None and hasattr(cv2, "QRCodeDetector"):
            self._classic_detector = cv2.QRCodeDetector()
        if self._classic_detector is None:
            return []

        decoded_values = []
        if hasattr(self._classic_detector, "detectAndDecodeMulti"):
            retval, decoded_info, _, _ = self._classic_detector.detectAndDecodeMulti(image_bgr)
            if retval and decoded_info:
                decoded_values.extend(
                    value.strip()
                    for value in decoded_info
                    if isinstance(value, str) and value.strip()
                )

        if decoded_values:
            return decoded_values

        single_value, _, _ = self._classic_detector.detectAndDecode(image_bgr)
        if isinstance(single_value, str) and single_value.strip():
            return [single_value.strip()]

        if hasattr(self._classic_detector, "detectAndDecodeCurved"):
            curved_output = self._classic_detector.detectAndDecodeCurved(image_bgr)
            if isinstance(curved_output, tuple):
                curved_value = curved_output[0] if curved_output else ""
            else:
                curved_value = curved_output
            if isinstance(curved_value, str) and curved_value.strip():
                return [curved_value.strip()]
        return []

    def _run_zxing_once(self, image_bgr) -> list[str]:
        if zxingcpp is None:
            return []

        gray = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY)
        values = []
        for result in zxingcpp.read_barcodes(gray):
            text = str(getattr(result, "text", "")).strip()
            if text:
                values.append(text)
        return values

    @staticmethod
    def _encode_image_png_base64(image_bgr) -> str:
        ok, encoded = cv2.imencode(".png", image_bgr, [int(cv2.IMWRITE_PNG_COMPRESSION), 1])
        if not ok:
            raise RuntimeError("Could not encode image for QReader service.")
        return base64.b64encode(encoded.tobytes()).decode("ascii")

    @staticmethod
    def _normalize_text_list(value: Any) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            candidates = [value]
        elif isinstance(value, (list, tuple)):
            candidates = value
        else:
            return []
        return [text.strip() for text in candidates if isinstance(text, str) and text.strip()]

    def _scan_with_qreader_service(self, image_bgr) -> list[str]:
        if not self._qreader_fallback_enabled:
            self._last_qreader_status = "disabled"
            return []
        if not self._qreader_service_url:
            self._last_qreader_status = "disabled"
            return []

        now = time.monotonic()
        if now - self._last_qreader_call_at < self._qreader_min_interval_sec:
            self._last_qreader_status = "throttled"
            return []
        self._last_qreader_call_at = now

        try:
            payload = {"imageBase64": self._encode_image_png_base64(image_bgr)}
            request_body = json.dumps(payload).encode("utf-8")
            request = urllib.request.Request(
                self._qreader_service_url,
                data=request_body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(request, timeout=self._qreader_timeout_sec) as response:
                response_bytes = response.read()
        except Exception as error:
            self._last_qreader_status = "unavailable"
            if now - self._last_qreader_warn_at >= self._warn_interval_sec:
                self._last_qreader_warn_at = now
                print(f"[SCAN WARN] QReader service unavailable: {error}")
            return []

        try:
            response_json = json.loads(response_bytes.decode("utf-8"))
        except json.JSONDecodeError:
            self._last_qreader_status = "invalid_response"
            if now - self._last_qreader_warn_at >= self._warn_interval_sec:
                self._last_qreader_warn_at = now
                print("[SCAN WARN] QReader service returned invalid JSON.")
            return []

        if not isinstance(response_json, dict):
            self._last_qreader_status = "invalid_response"
            return []
        if not response_json.get("ok", False):
            self._last_qreader_status = "error"
            if now - self._last_qreader_warn_at >= self._warn_interval_sec:
                self._last_qreader_warn_at = now
                error_message = response_json.get("error", "Unknown QReader error")
                print(f"[SCAN WARN] QReader service error: {error_message}")
            return []

        self._last_qreader_status = "ok"
        return self._normalize_text_list(response_json.get("decodedValues"))

    def _build_qreader_variants(self, image_bgr) -> list[Any]:
        variants = [np.ascontiguousarray(image_bgr)]
        height, width = image_bgr.shape[:2]
        for crop_ratio in (0.82, 0.68):
            crop_h = int(round(height * crop_ratio))
            crop_w = int(round(width * crop_ratio))
            y1 = max(0, (height - crop_h) // 2)
            x1 = max(0, (width - crop_w) // 2)
            crop = image_bgr[y1 : y1 + crop_h, x1 : x1 + crop_w]
            variants.append(np.ascontiguousarray(crop))
        return variants

    def _quick_presence_check(self, image_bgr) -> bool:
        if cv2 is None:
            return True

        detector = self._classic_detector
        if detector is None and hasattr(cv2, "QRCodeDetector"):
            detector = cv2.QRCodeDetector()
            self._classic_detector = detector
        if detector is None:
            return True

        height, width = image_bgr.shape[:2]
        max_side = max(height, width)
        work = image_bgr
        if max_side > self._presence_gate_max_side:
            scale = self._presence_gate_max_side / float(max_side)
            work = cv2.resize(
                image_bgr,
                dsize=None,
                fx=scale,
                fy=scale,
                interpolation=cv2.INTER_AREA,
            )

        try:
            found, points = detector.detect(work)
            if found and points is not None:
                return True
        except cv2.error:
            pass

        try:
            found_multi, points_multi = detector.detectMulti(work)
            if found_multi and points_multi is not None and len(points_multi):
                return True
        except cv2.error:
            pass

        return False

    def last_decoder(self) -> str:
        return self._last_decoder

    def last_presence_candidate(self):
        return self._last_presence_candidate

    def _log_model_warning(self, error: Exception):
        now = time.monotonic()
        if now - self._last_warn_at < self._warn_interval_sec:
            return
        self._last_warn_at = now

        error_text = str(error)
        if "matrix.cpp:806" in error_text and "roi" in error_text.lower():
            print("[SCAN WARN] WeChat ROI assertion on this frame. Skipped and continued.")
        else:
            print(f"[SCAN WARN] WeChat model frame error: {error}")

    def scan(self, image_bgr) -> list[str]:
        if image_bgr is None or image_bgr.ndim != 3:
            raise RuntimeError("Invalid image format for QR scan.")

        self._last_decoder = "none"
        self._last_presence_candidate = None
        now = time.monotonic()
        miss_counted = False
        force_heavy_phase = False

        presence_candidate = True
        if self._presence_gate_enabled:
            try:
                presence_candidate = self._quick_presence_check(image_bgr)
            except Exception:
                # Keep pipeline running even if presence check fails on some frames.
                presence_candidate = True
        self._last_presence_candidate = bool(presence_candidate)

        if not presence_candidate:
            self._miss_streak += 1
            miss_counted = True
            if self._miss_streak % self._presence_gate_bypass_every_n_misses != 0:
                self._last_decoder = "presence-gate"
                return []
            force_heavy_phase = True

        # Phase 1: Fast path for low-latency frames.
        for variant in self._build_fast_variants(image_bgr):
            try:
                decoded_values = self._run_zxing_once(variant)
                if decoded_values:
                    self._miss_streak = 0
                    self._last_decoder = "zxing-cpp"
                    return decoded_values
            except Exception:
                # zxing-cpp is optional; ignore per-frame decoder errors.
                pass

            try:
                decoded_values = self._run_classic_detector_once(variant)
                if decoded_values:
                    self._miss_streak = 0
                    self._last_decoder = "opencv-qrcodedetector"
                    return decoded_values
            except cv2.error:
                # Continue scanning other variants if classic detector fails on this frame.
                pass

        # No fast hit: evaluate whether to run the expensive fallback phase.
        if not miss_counted:
            self._miss_streak += 1
        heavy_phase_due = (
            force_heavy_phase
            or (
                self._miss_streak >= self._heavy_scan_after_misses
                and self._miss_streak % self._heavy_scan_every_n_misses == 0
                and (now - self._last_heavy_scan_at) >= self._heavy_scan_interval_sec
            )
        )
        if not heavy_phase_due:
            return []
        self._last_heavy_scan_at = now

        # Phase 2: Optional heavy remote fallback service.
        if self._miss_streak >= self._qreader_after_misses:
            for qreader_variant in self._build_qreader_variants(image_bgr):
                decoded_values = self._scan_with_qreader_service(qreader_variant)
                if decoded_values:
                    self._miss_streak = 0
                    self._last_decoder = "qreader-service"
                    return decoded_values

        # Phase 3: Local fallback chain.
        prefer_fast_local = (
            self._qreader_fallback_enabled
            and bool(self._qreader_service_url)
            and self._last_qreader_status == "ok"
        )
        local_variants = (
            self._build_fast_variants(image_bgr)
            if prefer_fast_local
            else self._build_heavy_variants(image_bgr)
        )
        allow_wechat = not prefer_fast_local

        last_model_error = None
        for index, variant in enumerate(local_variants):
            try:
                decoded_values = self._run_zxing_once(variant)
                if decoded_values:
                    self._miss_streak = 0
                    self._last_decoder = "zxing-cpp"
                    return decoded_values
            except Exception:
                pass

            try:
                decoded_values = self._run_classic_detector_once(variant)
                if decoded_values:
                    self._miss_streak = 0
                    self._last_decoder = "opencv-qrcodedetector"
                    return decoded_values
            except cv2.error:
                pass

            # WeChat is expensive; try it only on the first few heavy variants.
            if not allow_wechat or index > 2:
                continue
            try:
                decoded_values = self._run_model_once(variant)
                if decoded_values:
                    self._miss_streak = 0
                    self._last_decoder = "opencv-wechat"
                    return decoded_values
            except cv2.error as error:
                last_model_error = error
            except RuntimeError:
                pass

        if last_model_error is not None:
            self._log_model_warning(last_model_error)
        return []


def parse_json_request(raw_body: bytes) -> dict[str, Any]:
    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except json.JSONDecodeError as error:
        raise ValueError("Invalid JSON body.") from error

    if not isinstance(payload, dict):
        raise ValueError("JSON body must be an object.")
    return payload


def decode_image_base64(image_base64: str):
    if np is None or cv2 is None:
        raise RuntimeError("Missing dependencies: numpy and opencv-contrib-python")
    if not image_base64 or not isinstance(image_base64, str):
        raise ValueError("imageBase64 must be a non-empty string.")

    encoded = image_base64.split(",", 1)[-1]
    try:
        image_bytes = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as error:
        raise ValueError("imageBase64 is not valid base64.") from error

    image_array = np.frombuffer(image_bytes, dtype=np.uint8)
    image_bgr = cv2.imdecode(image_array, cv2.IMREAD_COLOR)
    if image_bgr is None:
        raise ValueError("Could not decode image data.")
    return image_bgr


class QRHandler(SimpleHTTPRequestHandler):
    def end_headers(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
        super().end_headers()

    def do_OPTIONS(self):
        self.send_response(204)
        self.end_headers()

    def do_POST(self):
        if self.path == "/api/qr":
            self.handle_qr_payload()
            return
        if self.path == "/api/scan":
            self.handle_scan_request()
            return

        self.send_error(404, "Endpoint not found.")

    def handle_qr_payload(self):
        content_length = int(self.headers.get("Content-Length", "0"))
        raw_body = self.rfile.read(content_length) if content_length > 0 else b""

        try:
            payload = parse_json_request(raw_body)
        except ValueError as error:
            self.send_json(400, {"ok": False, "error": str(error)})
            return

        print("[QR JSON]", json.dumps(payload, ensure_ascii=False))
        response = {
            "ok": True,
            "receivedAt": datetime.now(timezone.utc).isoformat(),
            "received": payload,
        }
        self.send_json(200, response)

    def handle_scan_request(self):
        content_length = int(self.headers.get("Content-Length", "0"))
        raw_body = self.rfile.read(content_length) if content_length > 0 else b""

        try:
            payload = parse_json_request(raw_body)
            image_base64 = payload.get("imageBase64", "")
            image_bgr = decode_image_base64(image_base64)
        except ValueError as error:
            self.send_json(400, {"ok": False, "error": str(error)})
            return
        except RuntimeError as error:
            self.send_json(500, {"ok": False, "error": str(error)})
            return

        if QR_SCANNER is None:
            self.send_json(500, {"ok": False, "error": "QR model is not initialized."})
            return

        try:
            started = time.perf_counter()
            decoded_values = QR_SCANNER.scan(image_bgr)
            inference_ms = round((time.perf_counter() - started) * 1000, 2)
        except RuntimeError as error:
            print("[SCAN ERROR]", error)
            self.send_json(500, {"ok": False, "error": str(error)})
            return
        except Exception as error:
            print("[SCAN ERROR]", error)
            self.send_json(500, {"ok": False, "error": f"Model inference failed: {error}"})
            return

        response = {
            "ok": True,
            "decodedValues": decoded_values,
            "count": len(decoded_values),
            "decoder": QR_SCANNER.last_decoder(),
            "presenceCandidate": QR_SCANNER.last_presence_candidate(),
            "inferenceMs": inference_ms,
            "scannedAt": datetime.now(timezone.utc).isoformat(),
        }
        self.send_json(200, response)

    def send_json(self, status_code: int, payload: dict[str, Any]):
        response_bytes = json.dumps(payload).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(response_bytes)))
        self.end_headers()
        self.wfile.write(response_bytes)


def run_server(
    host: str,
    port: int,
    public_host: str,
    https_enabled: bool,
    certfile: str,
    keyfile: str,
    model_repo: str,
    preload_model: bool,
    qreader_fallback_enabled: bool,
    qreader_service_url: str,
    qreader_timeout_ms: int,
    qreader_min_interval_ms: int,
):
    global QR_SCANNER
    QR_SCANNER = WeChatQRScanner(
        repo_id=model_repo,
        qreader_fallback_enabled=qreader_fallback_enabled,
        qreader_service_url=qreader_service_url,
        qreader_timeout_ms=qreader_timeout_ms,
        qreader_min_interval_ms=qreader_min_interval_ms,
    )
    if qreader_fallback_enabled and qreader_service_url.strip():
        print(f"QReader fallback service: {qreader_service_url.strip()}")
    if preload_model:
        print(f"Preloading WeChat fallback model from Hugging Face: {model_repo}")
        QR_SCANNER.ensure_ready()
        print("WeChat fallback model is ready.")

    handler = partial(QRHandler, directory=str(BASE_DIR))
    httpd = ThreadingHTTPServer((host, port), handler)

    scheme = "http"
    if https_enabled:
        cert_path = Path(certfile)
        key_path = Path(keyfile)
        if not cert_path.exists():
            raise FileNotFoundError(f"Certificate file not found: {cert_path}")
        if not key_path.exists():
            raise FileNotFoundError(f"Key file not found: {key_path}")

        ssl_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ssl_context.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))
        httpd.socket = ssl_context.wrap_socket(httpd.socket, server_side=True)
        scheme = "https"

    print(f"Listening on {scheme}://{host}:{port}")
    print(f"Public access URL: {scheme}://{public_host}:{port}")
    print("Open this URL in your browser to start scanning.")
    httpd.serve_forever()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="QR JSON receiver server")
    parser.add_argument("--host", default=HOST, help=f"Bind host (default: {HOST})")
    parser.add_argument("--port", type=int, default=PORT, help=f"Bind port (default: {PORT})")
    parser.add_argument(
        "--https",
        action=argparse.BooleanOptionalAction,
        default=HTTPS_ENABLED,
        help=f"Enable HTTPS (default: {HTTPS_ENABLED})",
    )
    parser.add_argument(
        "--certfile",
        default=str(CERT_FILE),
        help=f"TLS certificate file path (default: {CERT_FILE})",
    )
    parser.add_argument(
        "--keyfile",
        default=str(KEY_FILE),
        help=f"TLS private key file path (default: {KEY_FILE})",
    )
    parser.add_argument(
        "--public-host",
        default=PUBLIC_HOST,
        help=f"Public host/IP shown in logs (default: {PUBLIC_HOST})",
    )
    parser.add_argument(
        "--hf-model-repo",
        default=MODEL_REPO,
        help=f"Hugging Face model repo id (default: {MODEL_REPO})",
    )
    parser.add_argument(
        "--preload-model",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="Preload WeChat fallback model at startup (default: False)",
    )
    parser.add_argument(
        "--qreader-fallback",
        action=argparse.BooleanOptionalAction,
        default=QREADER_FALLBACK_ENABLED,
        help=f"Enable QReader HTTP fallback (default: {QREADER_FALLBACK_ENABLED})",
    )
    parser.add_argument(
        "--qreader-service-url",
        default=QREADER_SERVICE_URL,
        help=f"QReader HTTP endpoint URL (default: '{QREADER_SERVICE_URL}')",
    )
    parser.add_argument(
        "--qreader-timeout-ms",
        type=int,
        default=QREADER_TIMEOUT_MS,
        help=f"QReader HTTP timeout in ms (default: {QREADER_TIMEOUT_MS})",
    )
    parser.add_argument(
        "--qreader-min-interval-ms",
        type=int,
        default=QREADER_MIN_INTERVAL_MS,
        help=f"Minimum interval between QReader calls in ms (default: {QREADER_MIN_INTERVAL_MS})",
    )
    args = parser.parse_args()
    try:
        run_server(
            host=args.host,
            port=args.port,
            public_host=args.public_host,
            https_enabled=args.https,
            certfile=args.certfile,
            keyfile=args.keyfile,
            model_repo=args.hf_model_repo,
            preload_model=args.preload_model,
            qreader_fallback_enabled=args.qreader_fallback,
            qreader_service_url=args.qreader_service_url,
            qreader_timeout_ms=args.qreader_timeout_ms,
            qreader_min_interval_ms=args.qreader_min_interval_ms,
        )
    except FileNotFoundError as error:
        print(f"TLS config error: {error}")
        print("Provide valid --certfile and --keyfile paths.")
        raise SystemExit(1)
    except ssl.SSLError as error:
        print(f"TLS error: {error}")
        raise SystemExit(1)
    except RuntimeError as error:
        print(f"Runtime error: {error}")
        raise SystemExit(1)
    except OSError as error:
        if getattr(error, "winerror", None) == 10049:
            print(
                "Bind failed: the selected host is not a local interface. "
                "Use --host 0.0.0.0 for external access."
            )
        raise
