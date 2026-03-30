import argparse
import base64
import binascii
import json
import time
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

try:
    import cv2
except ImportError:
    cv2 = None

try:
    import numpy as np
except ImportError:
    np = None

try:
    from qreader import QReader
except ImportError:
    QReader = None


BASE_DIR = Path(__file__).resolve().parent
HOST = "127.0.0.1"
PORT = 8010


def parse_json_request(raw_body: bytes) -> dict:
    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except json.JSONDecodeError as error:
        raise ValueError("Invalid JSON body.") from error
    if not isinstance(payload, dict):
        raise ValueError("JSON body must be an object.")
    return payload


def decode_image_base64(image_base64: str):
    if cv2 is None or np is None:
        raise RuntimeError("Missing dependencies: opencv-python and numpy")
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


class QReaderEngine:
    def __init__(self, model_size: str, min_confidence: float, weights_folder: str | None):
        self.model_size = model_size
        self.min_confidence = min_confidence
        self.weights_folder = weights_folder
        self._reader = None

    def ensure_ready(self):
        if self._reader is not None:
            return
        if QReader is None:
            raise RuntimeError("qreader is not installed in this environment.")

        reader_kwargs = {
            "model_size": self.model_size,
            "min_confidence": self.min_confidence,
        }
        if self.weights_folder:
            reader_kwargs["weights_folder"] = self.weights_folder
        self._reader = QReader(**reader_kwargs)

    @staticmethod
    def _clean(values) -> list[str]:
        if values is None:
            return []
        if isinstance(values, str):
            candidates = [values]
        elif isinstance(values, (list, tuple)):
            candidates = list(values)
        else:
            return []

        seen = set()
        cleaned = []
        for item in candidates:
            if item is None or not isinstance(item, str):
                continue
            text = item.strip()
            if not text or text in seen:
                continue
            cleaned.append(text)
            seen.add(text)
        return cleaned

    def scan(self, image_bgr) -> list[str]:
        self.ensure_ready()
        try:
            decoded = self._reader.detect_and_decode(image=image_bgr, is_bgr=True)
        except TypeError:
            decoded = self._reader.detect_and_decode(image=image_bgr)
        return self._clean(decoded)


QREADER_ENGINE = None


class QReaderHandler(SimpleHTTPRequestHandler):
    def end_headers(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Allow-Methods", "POST,OPTIONS")
        super().end_headers()

    def do_OPTIONS(self):
        self.send_response(204)
        self.end_headers()

    def do_POST(self):
        if self.path != "/scan":
            self.send_error(404, "Endpoint not found.")
            return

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

        if QREADER_ENGINE is None:
            self.send_json(500, {"ok": False, "error": "QReader engine is not initialized."})
            return

        try:
            started = time.perf_counter()
            decoded_values = QREADER_ENGINE.scan(image_bgr)
            inference_ms = round((time.perf_counter() - started) * 1000, 2)
        except Exception as error:
            self.send_json(500, {"ok": False, "error": f"QReader inference failed: {error}"})
            return

        self.send_json(
            200,
            {
                "ok": True,
                "decodedValues": decoded_values,
                "count": len(decoded_values),
                "decoder": "qreader",
                "inferenceMs": inference_ms,
            },
        )

    def send_json(self, status_code: int, payload: dict):
        response_bytes = json.dumps(payload).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(response_bytes)))
        self.end_headers()
        self.wfile.write(response_bytes)


def run_server(
    host: str,
    port: int,
    model_size: str,
    min_confidence: float,
    weights_folder: str | None,
):
    global QREADER_ENGINE
    QREADER_ENGINE = QReaderEngine(
        model_size=model_size,
        min_confidence=min_confidence,
        weights_folder=weights_folder,
    )
    print("Loading QReader model...")
    QREADER_ENGINE.ensure_ready()
    print("QReader model is ready.")

    handler = partial(QReaderHandler, directory=str(BASE_DIR))
    httpd = ThreadingHTTPServer((host, port), handler)
    print(f"QReader service listening on http://{host}:{port}/scan")
    httpd.serve_forever()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="QReader scan microservice")
    parser.add_argument("--host", default=HOST, help=f"Bind host (default: {HOST})")
    parser.add_argument("--port", type=int, default=PORT, help=f"Bind port (default: {PORT})")
    parser.add_argument("--model-size", default="s", help="QReader model size: n|s|m|l")
    parser.add_argument(
        "--min-confidence",
        type=float,
        default=0.45,
        help="QReader min_confidence (default: 0.45)",
    )
    parser.add_argument(
        "--weights-folder",
        default=None,
        help="Optional weights folder for qreader/qrdet",
    )
    args = parser.parse_args()
    run_server(
        host=args.host,
        port=args.port,
        model_size=args.model_size,
        min_confidence=args.min_confidence,
        weights_folder=args.weights_folder,
    )
