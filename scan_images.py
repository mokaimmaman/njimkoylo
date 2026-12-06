#!/usr/bin/env python3
"""
Product Image Scanner — Adult Woman & Chinese/Korean Text Detector
==================================================================
Scans unique product image links (`data/unique_image_links.csv`) using:
  - Shortcut 1: Reuse `output/cleaning_report.csv` OCR results (Chinese status/text + jsDelivr URL).
  - Shortcut 2: Tag & skip tiny UI icons (`<150x150` `-tps-` / `/tfs/`) and `.gif`, while keeping thin
                UI banners for OCR and tagging supplier verification docs (`av-auth-doc`).
  - Shortcut 3: Normalize & deduplicate Alibaba resize/query URL suffixes (`canonical_url`), then
                propagate scan results back to every original row during `merge`.
  - Shortcut 4: Pre-tag confirmed adult women & separate child-girl links from
                `data/known_women_links.csv` (from `women-img-link.md`), and optionally skip the
                remaining previously-analyzed URLs from `output/cleaning_report.csv`.

Detection engines (100% free, CPU-friendly, no API keys required):
  - Chinese + Korean OCR:
      * RapidOCR (`ch_PP-OCRv4_det` + `cls` + `rec`) with anti-hallucination filters reused from
        `remove_chinese_text.py`.
      * Korean PP-OCRv5 mobile ONNX recognizer (`korean_PP-OCRv5_mobile_rec.onnx`) applied on the
        already-detected non-ASCII text boxes.
      * BOTH Chinese (Hanzi) and Korean (Hangul) set `has_chinese = true` (per user rule), while
        also recording `has_hanzi`, `has_korean`, `cjk_scripts`, and separate character counts.
  - Adult Woman vs Child Girl Detection (Dual Detector + Cropped SigLIP/CLIP):
      * Detector 1: `yolo11n.onnx` (class 0 = person, low threshold 0.18) — catches masked women,
        side/back profiles, circular inset badges, and faded background models.
      * Detector 2: `face_detection_yunet_2023mar.onnx` (OpenCV FaceDetectorYN, + 2x2 tile pass) —
        catches tiny peeking faces printed on product boxes and close-up eye/brow shots.
      * Classifier: `open-clip-torch` (`ViT-B-16-SigLIP-256` / fallback `ViT-B-32`) run per crop,
        taking MAX `woman_score` across real-person crops (never averaging mixed/family photos).
      * Child girls are categorized separately as `child_girl` (not mixed into adult `woman`).

Subcommands:
  prepare       Apply Shortcuts 1–4 and emit `manifest_rows.csv` + `manifest_tasks.csv`.
  shard         Execute scan for shard `k` of `N` (with threaded prefetch & resume checkpoints).
  merge         Combine shard outputs back into all 8,877 rows + filtered CSVs + `scan_summary.md`.
  benchmark     Evaluate detector/classifier recall & threshold sweep on local `cleaned-images/`.
  retry-errors  Re-scan only failed/error rows from an existing `image_scan_report.csv`.
"""

from __future__ import annotations

import argparse
import collections
import concurrent.futures
import csv
import glob
import io
import json
import math
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

# Heavy runtime libraries are imported lazily so `prepare` and `merge`
# run in seconds using only the Python standard library (zero pip install).
cv2: Any = None
np: Any = None
requests: Any = None
Image: Any = None
tqdm: Any = None


def _ensure_vision_imports() -> None:
    global cv2, np, requests, Image, tqdm
    if cv2 is not None:
        return
    import cv2 as _cv2
    import numpy as _np
    import requests as _requests
    from PIL import Image as _Image, ImageFile as _ImageFile
    from tqdm import tqdm as _tqdm

    _ImageFile.LOAD_TRUNCATED_IMAGES = True
    cv2 = _cv2
    np = _np
    requests = _requests
    Image = _Image
    tqdm = _tqdm

# ---------------------------------------------------------------------------
# Constants & Unicode Rules (reusing remove_chinese_text.py anti-hallucination)
# ---------------------------------------------------------------------------

HAN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
HANGUL_RE = re.compile(r"[\uac00-\ud7a3]")
PURE_ASCII_RE = re.compile(r"^[A-Za-z0-9\s.,:;/+\-=%°\"'()\[\]&_#@!?*~|]+$")

GEOMETRIC_SINGLE_HAN = set(
    "口回田日日目十丨一二三川山工丁厂冂凵匚囗乂了卜入八人几刀力又土士干千寸小大团国出合米木本水火井丰王主中品"
)
PURE_STRIPE_BOX_HAN = set("一二三丨十口回日目田川工冂凵匚囗米")

# Simple geometric Hangul syllables occasionally hallucinated on boxes/circles/stripes
NOISY_SINGLE_HANGUL = set("으이일미ㅁㅇㄱㄴㄷㄹ口로모오우아어호")

URL_TPS_RE = re.compile(r"-tps-(\d+)-(\d+)(?:\.[A-Za-z0-9]+|$)", re.IGNORECASE)
URL_TFS_RE = re.compile(r"/tfs/[^/]*?-(\d+)-(\d+)\.(?:png|jpe?g|gif|webp)", re.IGNORECASE)
URL_SUFFIX_RE = re.compile(r"(\.(?:jpe?g|png|webp|gif)).*$", re.IGNORECASE)

MAX_IMAGE_BYTES = 25 * 1024 * 1024  # 25 MB safety limit
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/128.0.0.0 Safari/537.36"
)

DEFAULT_MODEL_DIR = os.path.join(os.path.expanduser("~"), ".cache", "image_scanner_models")

MODEL_SOURCES: Dict[str, List[str]] = {
    "yolo11n.onnx": [
        "https://github.com/ultralytics/assets/releases/download/v8.4.0/yolo11n.onnx",
        "https://github.com/ultralytics/assets/releases/download/v8.3.0/yolo11n.onnx",
        "https://github.com/ultralytics/assets/releases/download/v8.4.0/yolov8n.onnx",
    ],
    "face_detection_yunet_2023mar.onnx": [
        "https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx",
        "https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx",
    ],
    "korean_PP-OCRv5_mobile_rec.onnx": [
        "https://github.com/ultralytics/assets/releases/download/v8.4.0/korean_PP-OCRv5_mobile_rec.onnx",
        "https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/onnx/PP-OCRv5/rec/korean_PP-OCRv5_rec_mobile.onnx",
    ],
    "ppocrv5_korean_dict.txt": [
        "https://raw.githubusercontent.com/PaddlePaddle/PaddleOCR/main/ppocr/utils/dict/ppocrv5_korean_dict.txt",
        "https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/paddle/PP-OCRv5/rec/korean_PP-OCRv5_rec_mobile/ppocrv5_korean_dict.txt",
    ],
    "korean_PP-OCRv4_rec_mobile.onnx": [
        "https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/onnx/PP-OCRv4/rec/korean_PP-OCRv4_rec_mobile.onnx",
    ],
}

TASK_FIELDS = [
    "task_id",
    "canonical_url",
    "primary_url",
    "fallback_urls",
    "row_count",
    "sample_file_name",
    "url_category",
    "url_width",
    "url_height",
    "needs_ocr",
    "needs_korean_only",
    "needs_woman_scan",
    "cached_has_chinese",
    "cached_has_hanzi",
    "cached_has_korean",
    "cached_cjk_scripts",
    "cached_chinese_char_count",
    "cached_hanzi_char_count",
    "cached_korean_char_count",
    "cached_chinese_text",
    "cached_korean_text",
    "cached_chinese_source",
    "cleaned_jsdelivr_url",
    "cached_has_woman",
    "cached_woman_score",
    "cached_child_girl_score",
    "cached_person_label",
    "cached_woman_source",
    "cached_detected_by",
    "local_cleaned_file",
]

SHARD_RESULT_FIELDS = [
    "canonical_url",
    "url_category",
    "width",
    "height",
    "slices_scanned",
    "has_person",
    "person_count",
    "face_count",
    "detected_by",
    "has_woman",
    "woman_score",
    "child_girl_score",
    "person_label",
    "woman_source",
    "has_chinese",
    "has_hanzi",
    "has_korean",
    "cjk_scripts",
    "chinese_char_count",
    "hanzi_char_count",
    "korean_char_count",
    "chinese_text",
    "korean_text",
    "chinese_source",
    "cleaned_jsdelivr_url",
    "status",
    "error",
]

FINAL_REPORT_FIELDS = [
    "row_id",
    "file name",
    "img link",
    "canonical_url",
    "is_dedup_alias",
    "url_category",
    "width",
    "height",
    "slices_scanned",
    "has_person",
    "person_count",
    "face_count",
    "detected_by",
    "has_woman",
    "woman_score",
    "child_girl_score",
    "person_label",
    "woman_source",
    "has_chinese",
    "has_hanzi",
    "has_korean",
    "cjk_scripts",
    "chinese_char_count",
    "hanzi_char_count",
    "korean_char_count",
    "chinese_text",
    "korean_text",
    "chinese_source",
    "cleaned_jsdelivr_url",
    "status",
    "error",
]

PROMPT_GROUPS: Dict[str, List[str]] = {
    "woman": [
        "a photo of an adult woman",
        "a female model holding or using a product",
        "a portrait of a young woman or female celebrity ambassador",
        "an elderly woman or older lady",
        "a woman wearing a face mask holding a product box",
        "back view or side profile of a woman",
        "a close-up of a woman's face, eyes, or eyebrows",
        "a small photo of a woman printed on a product box",
    ],
    "child_girl": [
        "a photo of a little girl child",
        "a young girl kid playing with a toy",
        "a toddler girl",
        "a small female child",
    ],
    "man": [
        "a photo of an adult man",
        "a male model holding or using a product",
        "a portrait of a businessman or adult male",
        "an elderly man with a beard or short hair",
        "back view or side profile of a man",
        "a muscular male athlete",
    ],
    "child_boy": [
        "a photo of a little boy child",
        "a baby or infant lying down",
        "a young boy kid playing with a toy",
        "a toddler boy",
    ],
    "non_human": [
        "a product photo with no people",
        "a close-up of a machine, appliance, tool, or gadget",
        "a toy car, toy gun, or plastic object without a person",
        "a plastic mannequin, doll, or action figure",
        "a cartoon character, anime drawing, or illustration",
        "a blank box, icon, logo, text banner, or background",
    ],
}

# ---------------------------------------------------------------------------
# URL Helpers (Shortcuts 2 & 3)
# ---------------------------------------------------------------------------


def canonicalize_url(url: str) -> str:
    """Strip query/fragment and Alibaba resize/webp suffixes to deduplicate equivalent URLs."""
    u = (url or "").strip()
    u = re.sub(r"[?#].*$", "", u)
    u = URL_SUFFIX_RE.sub(r"\1", u)
    return u


def classify_url_category(canonical_url: str) -> Tuple[str, str, str]:
    """
    Classify URL into:
      - ui_icon:   explicit `-tps-W-H` or `/tfs/...-W-H` where BOTH W < 150 and H < 150
      - gif_icon:  animated `.gif`
      - ui_banner: explicit `-tps-W-H` or `/tfs/...-W-H` where ONE side < 150 (OCR still runs!)
      - auth_doc:  supplier verification / certificate image (`av-auth-doc`)
      - product:   everything else
    Returns (category, url_width_str, url_height_str).
    """
    low = canonical_url.lower()
    m = URL_TPS_RE.search(canonical_url) or URL_TFS_RE.search(canonical_url)
    w_str, h_str = "", ""
    dims: Optional[Tuple[int, int]] = None
    if m:
        w, h = int(m.group(1)), int(m.group(2))
        w_str, h_str = str(w), str(h)
        dims = (w, h)

    if low.endswith(".gif"):
        return ("gif_icon", w_str, h_str)
    if dims is not None:
        w, h = dims
        if w < 150 and h < 150:
            return ("ui_icon", w_str, h_str)
        if w < 150 or h < 150:
            return ("ui_banner", w_str, h_str)
    if "av-auth-doc" in low:
        return ("auth_doc", w_str, h_str)
    return ("product", w_str, h_str)


def choose_primary_and_fallbacks(canon: str, raw_urls: Sequence[str]) -> Tuple[str, List[str]]:
    """
    Prefer the unresized raw URL matching `canon` if present; otherwise prefer `canon`
    (with raw variants as fallbacks in case the unresized path returns 404).
    """
    seen = set()
    ordered: List[str] = []
    # Exact canonical match among raw URLs first
    for u in raw_urls:
        if u == canon and u not in seen:
            ordered.append(u)
            seen.add(u)
    # Next prefer raw URLs without tiny `_110x` thumbnails
    for u in raw_urls:
        if "_110x" not in u and u not in seen:
            ordered.append(u)
            seen.add(u)
    # Then canonical itself if not yet listed
    if canon not in seen:
        ordered.append(canon)
        seen.add(canon)
    # Finally any remaining raw URLs
    for u in raw_urls:
        if u not in seen:
            ordered.append(u)
            seen.add(u)
    return ordered[0], ordered[1:]


def bool_str(v: bool) -> str:
    return "true" if v else "false"


def truncate_text(s: str, max_len: int) -> str:
    s = (s or "").replace("\r", " ").replace("\n", " ").strip()
    if len(s) <= max_len:
        return s
    return s[: max_len - 1].rstrip() + "…"


# ---------------------------------------------------------------------------
# Model Download & Caching
# ---------------------------------------------------------------------------


def make_http_session(retries: int = 3, pool_size: int = 16) -> Any:
    _ensure_vision_imports()
    from requests.adapters import HTTPAdapter
    from urllib3.util.retry import Retry

    sess = requests.Session()
    retry = Retry(
        total=retries,
        connect=retries,
        read=retries,
        status=retries,
        backoff_factor=0.6,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset(["GET", "HEAD"]),
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry, pool_connections=pool_size, pool_maxsize=pool_size)
    sess.mount("http://", adapter)
    sess.mount("https://", adapter)
    sess.headers.update(
        {
            "User-Agent": USER_AGENT,
            "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8",
        }
    )
    return sess


def ensure_model_file(filename: str, model_dir: str, min_bytes: int = 1024) -> Optional[str]:
    """Download a model file into `model_dir` if not already cached and valid (rejects LFS pointers)."""
    os.makedirs(model_dir, exist_ok=True)
    dst = os.path.join(model_dir, filename)
    if os.path.isfile(dst) and os.path.getsize(dst) >= min_bytes:
        # Guard against accidentally cached Git LFS text pointer
        if filename.endswith(".onnx"):
            with open(dst, "rb") as f:
                head = f.read(40)
            if not head.startswith(b"version https://git-lfs"):
                return dst
        else:
            return dst

    urls = MODEL_SOURCES.get(filename, [])
    if not urls:
        return None

    sess = make_http_session(retries=2, pool_size=4)
    tmp = dst + ".part"
    for url in urls:
        try:
            print(f"[model] Downloading {filename} from {url} ...", flush=True)
            with sess.get(url, stream=True, timeout=(15, 120), allow_redirects=True) as r:
                if r.status_code != 200:
                    print(f"[model] HTTP {r.status_code} for {url}", flush=True)
                    continue
                total = 0
                with open(tmp, "wb") as f:
                    for chunk in r.iter_content(chunk_size=131072):
                        if chunk:
                            f.write(chunk)
                            total += len(chunk)
            if total < min_bytes:
                print(f"[model] File too small ({total} bytes) from {url}", flush=True)
                continue
            if filename.endswith(".onnx"):
                with open(tmp, "rb") as f:
                    head = f.read(40)
                if head.startswith(b"version https://git-lfs"):
                    print(f"[model] Got Git LFS pointer from {url}, trying next mirror", flush=True)
                    continue
            os.replace(tmp, dst)
            print(f"[model] Ready: {dst} ({total / (1024 * 1024):.2f} MB)", flush=True)
            return dst
        except Exception as exc:
            print(f"[model] Failed {url}: {exc}", flush=True)
        finally:
            if os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass
    return None


# ---------------------------------------------------------------------------
# Image Loading & Tall-Strip Slicing
# ---------------------------------------------------------------------------


def decode_image_bytes(raw: bytes) -> Optional[np.ndarray]:
    """Decode JPEG/PNG/WebP/BMP/GIF-frame bytes into BGR uint8 numpy array."""
    if not raw:
        return None
    arr = np.frombuffer(raw, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if img is not None and img.size > 0:
        return img
    # Fallback to Pillow (handles animated WebP, weird ICC/EXIF profiles, CMYK JPEGs)
    try:
        with Image.open(io.BytesIO(raw)) as pil:
            if getattr(pil, "n_frames", 1) > 1:
                pil.seek(0)
            rgb = np.array(pil.convert("RGB"))
            return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
    except Exception:
        return None


def download_image(
    sess: requests.Session,
    primary_url: str,
    fallback_urls: Sequence[str],
    timeout: float = 20.0,
) -> Tuple[Optional[np.ndarray], str]:
    """Fetch image trying primary URL, fallback URLs, and with/without 1688 Referer."""
    candidates = [primary_url] + [u for u in fallback_urls if u and u != primary_url]
    last_err = "unknown_error"
    header_variants = [
        {"Referer": "https://detail.1688.com/"},
        {},
    ]
    for url in candidates:
        for hdrs in header_variants:
            try:
                with sess.get(url, headers=hdrs, stream=True, timeout=(10.0, timeout)) as r:
                    if r.status_code == 403 and hdrs:
                        last_err = f"http_403 ({url})"
                        continue
                    if r.status_code != 200:
                        last_err = f"http_{r.status_code}"
                        break
                    cl = r.headers.get("Content-Length")
                    if cl and cl.isdigit() and int(cl) > MAX_IMAGE_BYTES:
                        return None, f"too_large_{int(cl)}_bytes"
                    buf = io.BytesIO()
                    total = 0
                    for chunk in r.iter_content(chunk_size=65536):
                        if chunk:
                            total += len(chunk)
                            if total > MAX_IMAGE_BYTES:
                                return None, "too_large_stream"
                            buf.write(chunk)
                    img = decode_image_bytes(buf.getvalue())
                    if img is None:
                        last_err = "decode_failed"
                        break
                    return img, ""
            except requests.Timeout:
                last_err = "timeout"
            except requests.RequestException as exc:
                last_err = f"request_error:{type(exc).__name__}"
                break
    return None, last_err


def resize_max_side(img_bgr: np.ndarray, max_side: int) -> np.ndarray:
    h, w = img_bgr.shape[:2]
    m = max(h, w)
    if m <= max_side:
        return img_bgr
    scale = max_side / float(m)
    nw, nh = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
    return cv2.resize(img_bgr, (nw, nh), interpolation=cv2.INTER_AREA)


def slice_tall_image(img_bgr: np.ndarray, max_width: int = 1280, max_slices: int = 12) -> List[np.ndarray]:
    """
    Split very tall 1688 detail-page strip images (`h > 1600` and `h/w > 1.8`) into
    overlapping horizontal bands so neither small CJK text nor small models vanish on resize.
    """
    h, w = img_bgr.shape[:2]
    if w > max_width:
        scale = max_width / float(w)
        img_bgr = cv2.resize(
            img_bgr,
            (max_width, max(1, int(round(h * scale)))),
            interpolation=cv2.INTER_AREA,
        )
        h, w = img_bgr.shape[:2]

    if h <= 1600 or (h / float(max(1, w))) <= 1.8:
        return [resize_max_side(img_bgr, 1280)]

    slice_h = min(1400, max(960, int(w * 1.45)))
    overlap = 180
    step = max(400, slice_h - overlap)
    starts = list(range(0, max(1, h - slice_h + 1), step))
    if not starts or starts[-1] + slice_h < h:
        starts.append(max(0, h - slice_h))

    if len(starts) > max_slices:
        idxs = np.linspace(0, len(starts) - 1, max_slices, dtype=int)
        starts = [starts[i] for i in sorted(set(int(x) for x in idxs))]

    return [img_bgr[y : min(h, y + slice_h), :] for y in starts]


# ---------------------------------------------------------------------------
# Chinese + Korean OCR Engine (Korean ALSO marks has_chinese = true)
# ---------------------------------------------------------------------------


class OnnxKoreanRecognizer:
    """Lightweight PaddleOCR PP-OCRv4/v5 Korean CTC recognizer via onnxruntime."""

    def __init__(self, model_path: str, dict_path: Optional[str] = None, intra_threads: int = 2):
        import onnxruntime as ort

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = max(1, intra_threads)
        opts.inter_op_num_threads = 1
        opts.log_severity_level = 3
        self.sess = ort.InferenceSession(model_path, sess_options=opts, providers=["CPUExecutionProvider"])
        self.input_name = self.sess.get_inputs()[0].name
        in_shape = self.sess.get_inputs()[0].shape
        self.img_h = int(in_shape[2]) if len(in_shape) >= 4 and isinstance(in_shape[2], int) else 48
        out_shape = self.sess.get_outputs()[0].shape
        self.num_classes = int(out_shape[-1]) if isinstance(out_shape[-1], int) else 0

        meta = self.sess.get_modelmeta().custom_metadata_map or {}
        raw_chars: List[str] = []
        if "character" in meta and meta["character"].strip():
            raw_chars = [line.rstrip("\r\n") for line in meta["character"].splitlines()]
        elif dict_path and os.path.isfile(dict_path):
            with open(dict_path, "r", encoding="utf-8-sig") as f:
                raw_chars = [line.rstrip("\r\n") for line in f]
        else:
            raise ValueError(f"No character dictionary embedded in {model_path} and no dict_path provided")

        # Align CTC vocabulary: index 0 is CTC blank
        self.chars = ["blank"] + raw_chars
        if self.num_classes > 0:
            while len(self.chars) < self.num_classes:
                self.chars.append(" ")
        else:
            self.chars.append(" ")

    def _preprocess_batch(self, crops_bgr: Sequence[np.ndarray]) -> np.ndarray:
        img_h = self.img_h
        max_wh = 320.0 / float(img_h)
        for c in crops_bgr:
            ch, cw = c.shape[:2]
            if ch > 0:
                max_wh = max(max_wh, cw / float(ch))
        target_w = min(960, max(32, int(math.ceil(img_h * max_wh))))

        batch = np.zeros((len(crops_bgr), 3, img_h, target_w), dtype=np.float32)
        for i, c in enumerate(crops_bgr):
            ch, cw = c.shape[:2]
            if ch <= 0 or cw <= 0:
                continue
            ratio = cw / float(ch)
            rw = min(target_w, max(1, int(math.ceil(img_h * ratio))))
            interp = cv2.INTER_CUBIC if ch < img_h else cv2.INTER_AREA
            resized = cv2.resize(c, (rw, img_h), interpolation=interp)
            # PaddleOCR standard normalization: BGR/255 -> (x - 0.5) / 0.5
            norm = (resized.astype(np.float32) / 255.0 - 0.5) / 0.5
            batch[i, :, :, :rw] = norm.transpose((2, 0, 1))
        return batch

    def recognize(self, crops_bgr: Sequence[np.ndarray], batch_size: int = 8) -> List[Tuple[str, float]]:
        if not crops_bgr:
            return []
        results: List[Tuple[str, float]] = []
        n_vocab = len(self.chars)
        for start in range(0, len(crops_bgr), batch_size):
            chunk = crops_bgr[start : start + batch_size]
            inp = self._preprocess_batch(chunk)
            preds = self.sess.run(None, {self.input_name: inp})[0]  # (B, T, C)
            if preds.size > 0 and (float(preds.min()) < -0.05 or float(preds.max()) > 1.05):
                shifted = preds - preds.max(axis=2, keepdims=True)
                ex = np.exp(shifted)
                preds = ex / np.maximum(1e-9, ex.sum(axis=2, keepdims=True))
            pred_idxs = preds.argmax(axis=2)
            pred_probs = preds.max(axis=2)
            for idxs, probs in zip(pred_idxs, pred_probs):
                chars_out: List[str] = []
                scores_out: List[float] = []
                prev = -1
                for idx, prob in zip(idxs, probs):
                    ii = int(idx)
                    if ii != 0 and ii != prev and ii < n_vocab:
                        chars_out.append(self.chars[ii])
                        scores_out.append(float(prob))
                    prev = ii
                txt = "".join(chars_out).strip()
                sc = float(np.mean(scores_out)) if scores_out else 0.0
                results.append((txt, sc))
        return results


def filter_hanzi_lines(recs: Sequence[Tuple[str, float]]) -> Tuple[List[str], int]:
    """Filter genuine Chinese (Hanzi) text lines using remove_chinese_text.py anti-hallucination rules."""
    strong = 0
    for txt, score in recs:
        han = HAN_RE.findall(txt)
        if len(han) >= 2 and score >= 0.68:
            if len(set(han)) == 1 and len(txt.strip()) == len(han) and score < 0.80:
                continue
            strong += 1
        elif len(han) == 1 and han[0] not in GEOMETRIC_SINGLE_HAN and score >= 0.88:
            strong += 1

    accepted: List[str] = []
    total_chars = 0
    for txt, score in recs:
        t = (txt or "").strip()
        han = HAN_RE.findall(t)
        if not han:
            continue
        if len(han) == 1:
            ch = han[0]
            if score < 0.76:
                continue
            if ch in PURE_STRIPE_BOX_HAN and len(t) == 1 and score < 0.94:
                continue
            if ch in GEOMETRIC_SINGLE_HAN and strong == 0:
                continue
            if strong == 0 and score < 0.90:
                continue
        else:
            if len(set(han)) == 1 and len(t) == len(han) and score < 0.78:
                continue
            if score < 0.64:
                continue
        accepted.append(t)
        total_chars += len(han)
    return accepted, total_chars


def filter_korean_lines(
    ko_recs: Sequence[Tuple[str, float, str, float]],
) -> Tuple[List[str], int]:
    """
    Filter genuine Korean (Hangul) text lines.
    Each item is (ko_text, ko_score, ch_text, ch_score).
    """
    def _vetoed_by_ch(hg_len: int, ko_sc: float, ch_txt: str, ch_sc: float) -> bool:
        st = (ch_txt or "").strip()
        han = HAN_RE.findall(st)
        # Skip if Chinese rec was clearly more confident with matching/longer Hanzi
        if len(han) >= 2 and (len(han) >= 3 or len(han) >= hg_len):
            if ch_sc >= 0.82 and ch_sc >= ko_sc + 0.08:
                return True
        # Skip low-res English/numeric line when Chinese rec reads cleaner pure ASCII
        if st and PURE_ASCII_RE.match(st) and ch_sc >= 0.75 and ch_sc >= ko_sc + 0.14:
            return True
        return False

    strong = 0
    for ko_txt, ko_sc, ch_txt, ch_sc in ko_recs:
        t = (ko_txt or "").strip()
        hg = HANGUL_RE.findall(t)
        if not hg or _vetoed_by_ch(len(hg), ko_sc, ch_txt, ch_sc):
            continue
        if len(set(hg)) == 1 and len(t) == len(hg) and ko_sc < 0.85:
            continue
        if (len(hg) >= 3 and ko_sc >= 0.54) or (len(hg) == 2 and ko_sc >= 0.62):
            strong += 1

    accepted: List[str] = []
    total_chars = 0
    for ko_txt, ko_sc, ch_txt, ch_sc in ko_recs:
        t = (ko_txt or "").strip()
        hg = HANGUL_RE.findall(t)
        if not hg:
            continue
        if _vetoed_by_ch(len(hg), ko_sc, ch_txt, ch_sc):
            continue
        if len(hg) == 1:
            ch = hg[0]
            if ch in NOISY_SINGLE_HANGUL and strong == 0:
                continue
            if strong == 0 and ko_sc < 0.90:
                continue
            if strong > 0 and ko_sc < 0.78:
                continue
            if ch_sc >= ko_sc - 0.08 and len(ch_txt.strip()) >= 1:
                continue
        elif len(hg) == 2:
            if len(set(hg)) == 1 and len(t) == len(hg) and ko_sc < 0.84:
                continue
            if ko_sc < 0.58:
                continue
        else:
            if len(set(hg)) == 1 and len(t) == len(hg) and ko_sc < 0.84:
                continue
            if ko_sc < 0.50:
                continue
        accepted.append(t)
        total_chars += len(hg)
    return accepted, total_chars


class CjkOcrEngine:
    """Runs padded PP-OCRv4 text detection once, then Chinese rec + optional Korean rec."""

    def __init__(self, model_dir: str, enable_korean: bool = True, intra_threads: int = 2):
        from rapidocr_onnxruntime import RapidOCR

        self.ocr = RapidOCR(
            intra_op_num_threads=max(1, intra_threads),
            inter_op_num_threads=1,
            text_score=0.01,
        )
        self.korean_rec: Optional[OnnxKoreanRecognizer] = None
        if enable_korean:
            self.korean_rec = self._load_korean_rec(model_dir, intra_threads)

    @staticmethod
    def _load_korean_rec(model_dir: str, intra_threads: int) -> Optional[OnnxKoreanRecognizer]:
        # 1) Try PP-OCRv5 mobile Korean ONNX (GitHub fast CDN) + PaddleOCR v5 Korean dict
        m_v5 = ensure_model_file("korean_PP-OCRv5_mobile_rec.onnx", model_dir, min_bytes=500_000)
        if m_v5:
            d_v5 = ensure_model_file("ppocrv5_korean_dict.txt", model_dir, min_bytes=1_000)
            try:
                rec = OnnxKoreanRecognizer(m_v5, dict_path=d_v5, intra_threads=intra_threads)
                print(f"[ocr] Korean PP-OCRv5 recognizer loaded (vocab={len(rec.chars)})", flush=True)
                return rec
            except Exception as exc:
                print(f"[ocr] Failed initializing Korean PP-OCRv5: {exc}", flush=True)

        # 2) Fallback: RapidOCR PP-OCRv4 Korean ONNX (dict embedded)
        m_v4 = ensure_model_file("korean_PP-OCRv4_rec_mobile.onnx", model_dir, min_bytes=500_000)
        if m_v4:
            try:
                rec = OnnxKoreanRecognizer(m_v4, dict_path=None, intra_threads=intra_threads)
                print(f"[ocr] Korean PP-OCRv4 recognizer loaded (vocab={len(rec.chars)})", flush=True)
                return rec
            except Exception as exc:
                print(f"[ocr] Failed initializing Korean PP-OCRv4: {exc}", flush=True)

        print("[ocr] WARNING: Korean OCR model unavailable; only Chinese Hanzi OCR will run.", flush=True)
        return None

    def scan_slices(
        self,
        slices_bgr: Sequence[np.ndarray],
        korean_only: bool = False,
        pad: int = 20,
    ) -> Dict[str, Any]:
        hanzi_seen: List[str] = []
        hanzi_set = set()
        hanzi_chars_total = 0

        korean_seen: List[str] = []
        korean_set = set()
        korean_chars_total = 0

        for sl in slices_bgr:
            padded = cv2.copyMakeBorder(sl, pad, pad, pad, pad, cv2.BORDER_REPLICATE)
            dt_boxes, _ = self.ocr.text_det(padded)
            if dt_boxes is None or len(dt_boxes) == 0:
                continue
            dt_boxes = self.ocr.sorted_boxes(dt_boxes)
            crops = self.ocr.get_crop_img_list(padded, dt_boxes)
            if not crops:
                continue
            if getattr(self.ocr, "use_cls", False) and self.ocr.text_cls is not None:
                try:
                    crops, _, _ = self.ocr.text_cls(crops)
                except Exception:
                    pass

            ch_recs_raw, _ = self.ocr.text_rec(crops)
            ch_recs: List[Tuple[str, float]] = [
                (str(t or ""), float(s or 0.0)) for t, s in ch_recs_raw
            ]

            if not korean_only:
                h_lines, _ = filter_hanzi_lines(ch_recs)
                for line in h_lines:
                    if line not in hanzi_set:
                        hanzi_set.add(line)
                        hanzi_seen.append(line)
                        hanzi_chars_total += len(HAN_RE.findall(line))

            if self.korean_rec is not None:
                # Select crops NOT already confident pure-ASCII English/numbers
                ko_cand_indices: List[int] = []
                for idx, (ch_txt, ch_sc) in enumerate(ch_recs):
                    st = ch_txt.strip()
                    if st and ch_sc >= 0.88 and PURE_ASCII_RE.match(st):
                        continue
                    # Also skip tiny crops unlikely to hold legible Hangul
                    ch, cw = crops[idx].shape[:2]
                    if ch < 8 or cw < 10:
                        continue
                    # Skip if Chinese rec already gave strong clean multi-char Hanzi (>= 3 chars, >= 0.90)
                    han = HAN_RE.findall(st)
                    if len(han) >= 3 and ch_sc >= 0.90:
                        continue
                    ko_cand_indices.append(idx)

                if ko_cand_indices:
                    ko_crops = [crops[i] for i in ko_cand_indices]
                    ko_out = self.korean_rec.recognize(ko_crops)
                    paired = [
                        (kt, ks, ch_recs[ci][0], ch_recs[ci][1])
                        for ci, (kt, ks) in zip(ko_cand_indices, ko_out)
                    ]
                    k_lines, _ = filter_korean_lines(paired)
                    for line in k_lines:
                        if line not in korean_set:
                            korean_set.add(line)
                            korean_seen.append(line)
                            korean_chars_total += len(HANGUL_RE.findall(line))

        has_hanzi = len(hanzi_seen) > 0
        has_korean = len(korean_seen) > 0
        # Per user rule: Korean text ALSO marks has_chinese = true
        has_chinese = has_hanzi or has_korean

        if has_hanzi and has_korean:
            scripts = "chinese+korean"
        elif has_hanzi:
            scripts = "chinese"
        elif has_korean:
            scripts = "korean"
        else:
            scripts = "none"

        combined_snippets = list(hanzi_seen) + [f"[KO] {k}" for k in korean_seen]
        return {
            "has_chinese": has_chinese,
            "has_hanzi": has_hanzi,
            "has_korean": has_korean,
            "cjk_scripts": scripts,
            "hanzi_char_count": hanzi_chars_total,
            "korean_char_count": korean_chars_total,
            "chinese_char_count": hanzi_chars_total + korean_chars_total,
            "chinese_text": truncate_text(" | ".join(combined_snippets), 420),
            "korean_text": truncate_text(" | ".join(korean_seen), 260),
        }


# ---------------------------------------------------------------------------
# Dual Woman Detector (YOLO11n person + OpenCV YuNet face) + CLIP/SigLIP
# ---------------------------------------------------------------------------


def box_iou(a: Tuple[int, int, int, int], b: Tuple[int, int, int, int]) -> float:
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    iw, ih = max(0, ix2 - ix1), max(0, iy2 - iy1)
    inter = iw * ih
    if inter <= 0:
        return 0.0
    area_a = max(1, (ax2 - ax1) * (ay2 - ay1))
    area_b = max(1, (bx2 - bx1) * (by2 - by1))
    return inter / float(area_a + area_b - inter)


class YoloPersonDetector:
    """Pure onnxruntime YOLOv8/YOLO11 COCO person detector (class 0 = person)."""

    def __init__(self, model_path: str, input_size: int = 640, intra_threads: int = 2):
        import onnxruntime as ort

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = max(1, intra_threads)
        opts.inter_op_num_threads = 1
        opts.log_severity_level = 3
        self.sess = ort.InferenceSession(model_path, sess_options=opts, providers=["CPUExecutionProvider"])
        self.input_name = self.sess.get_inputs()[0].name
        in_shape = self.sess.get_inputs()[0].shape
        if len(in_shape) == 4 and isinstance(in_shape[2], int) and isinstance(in_shape[3], int):
            self.input_size = int(in_shape[2])
        else:
            self.input_size = input_size

    def _letterbox(self, img_bgr: np.ndarray) -> Tuple[np.ndarray, float, int, int]:
        sz = self.input_size
        h, w = img_bgr.shape[:2]
        scale = min(sz / float(w), sz / float(h))
        nw, nh = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
        resized = cv2.resize(img_bgr, (nw, nh), interpolation=cv2.INTER_LINEAR)
        canvas = np.full((sz, sz, 3), 114, dtype=np.uint8)
        px = (sz - nw) // 2
        py = (sz - nh) // 2
        canvas[py : py + nh, px : px + nw] = resized
        rgb = cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB)
        blob = (rgb.astype(np.float32) / 255.0).transpose(2, 0, 1)[None, ...]
        return blob, scale, px, py

    def detect_persons(
        self,
        img_bgr: np.ndarray,
        conf_thr: float = 0.18,
        iou_thr: float = 0.50,
    ) -> List[Tuple[int, int, int, int, float]]:
        h, w = img_bgr.shape[:2]
        blob, scale, px, py = self._letterbox(img_bgr)
        out = self.sess.run(None, {self.input_name: blob})[0]
        if out.ndim == 3:
            out = out[0]

        boxes_xywh: List[List[int]] = []
        boxes_xyxy: List[Tuple[int, int, int, int]] = []
        scores: List[float] = []

        # Case A: End-to-end NMS-free export (N, 6) = [x1, y1, x2, y2, score, cls]
        if out.ndim == 2 and out.shape[1] == 6:
            for row in out:
                sc = float(row[4])
                cls_id = int(round(float(row[5])))
                if cls_id != 0 or sc < conf_thr:
                    continue
                x1 = int(np.clip((row[0] - px) / scale, 0, w))
                y1 = int(np.clip((row[1] - py) / scale, 0, h))
                x2 = int(np.clip((row[2] - px) / scale, 0, w))
                y2 = int(np.clip((row[3] - py) / scale, 0, h))
                if (x2 - x1) >= 18 and (y2 - y1) >= 18:
                    boxes_xyxy.append((x1, y1, x2, y2))
                    boxes_xywh.append([x1, y1, x2 - x1, y2 - y1])
                    scores.append(sc)
        else:
            # Case B: Standard YOLOv8/YOLO11 export (84, 8400) or (8400, 84)
            preds = out.T if out.shape[0] < out.shape[1] else out  # (N, 4+C)
            person_scores = preds[:, 4]  # class 0 = person
            mask = person_scores >= conf_thr
            if not np.any(mask):
                return []
            sel = preds[mask]
            sel_scores = person_scores[mask]
            cx, cy, bw, bh = sel[:, 0], sel[:, 1], sel[:, 2], sel[:, 3]
            x1s = np.clip((cx - bw * 0.5 - px) / scale, 0, w)
            y1s = np.clip((cy - bh * 0.5 - py) / scale, 0, h)
            x2s = np.clip((cx + bw * 0.5 - px) / scale, 0, w)
            y2s = np.clip((cy + bh * 0.5 - py) / scale, 0, h)
            for x1, y1, x2, y2, sc in zip(x1s, y1s, x2s, y2s, sel_scores):
                ix1, iy1, ix2, iy2 = int(x1), int(y1), int(x2), int(y2)
                if (ix2 - ix1) >= 18 and (iy2 - iy1) >= 18:
                    boxes_xyxy.append((ix1, iy1, ix2, iy2))
                    boxes_xywh.append([ix1, iy1, ix2 - ix1, iy2 - iy1])
                    scores.append(float(sc))

        if not boxes_xywh:
            return []

        keep = cv2.dnn.NMSBoxes(boxes_xywh, scores, conf_thr, iou_thr)
        if keep is None or len(keep) == 0:
            return []
        idxs = [int(i) for i in np.array(keep).reshape(-1)]
        results = [(*boxes_xyxy[i], scores[i]) for i in idxs]
        results.sort(key=lambda t: t[4], reverse=True)
        return results


class YuNetFaceDetector:
    """OpenCV FaceDetectorYN wrapper with optional 2x2 overlapping tile pass for tiny box faces."""

    def __init__(self, model_path: str, score_thr: float = 0.55, nms_thr: float = 0.35):
        self.score_thr = score_thr
        self.detector = cv2.FaceDetectorYN.create(
            model=model_path,
            config="",
            input_size=(320, 320),
            score_threshold=score_thr,
            nms_threshold=nms_thr,
            top_k=500,
        )

    def _run_single(self, img_bgr: np.ndarray, min_score: float) -> List[Tuple[int, int, int, int, float]]:
        h, w = img_bgr.shape[:2]
        if w < 32 or h < 32:
            return []
        self.detector.setInputSize((w, h))
        _, faces = self.detector.detect(img_bgr)
        if faces is None or len(faces) == 0:
            return []
        out: List[Tuple[int, int, int, int, float]] = []
        for f in faces:
            sc = float(f[-1])
            if sc < min_score:
                continue
            fx, fy, fw, fh = float(f[0]), float(f[1]), float(f[2]), float(f[3])
            if fw < 14 or fh < 14:
                continue
            x1 = max(0, int(round(fx)))
            y1 = max(0, int(round(fy)))
            x2 = min(w, int(round(fx + fw)))
            y2 = min(h, int(round(fy + fh)))
            if (x2 - x1) >= 14 and (y2 - y1) >= 14:
                out.append((x1, y1, x2, y2, sc))
        return out

    def detect_faces(
        self,
        img_bgr: np.ndarray,
        enable_tile_pass: bool = True,
    ) -> List[Tuple[int, int, int, int, float]]:
        h, w = img_bgr.shape[:2]
        scale = 1.0
        work = img_bgr
        if max(h, w) > 960:
            scale = 960.0 / float(max(h, w))
            work = cv2.resize(
                img_bgr,
                (max(32, int(round(w * scale))), max(32, int(round(h * scale)))),
                interpolation=cv2.INTER_AREA,
            )

        found: List[Tuple[int, int, int, int, float]] = []
        for x1, y1, x2, y2, sc in self._run_single(work, self.score_thr):
            found.append(
                (
                    int(round(x1 / scale)),
                    int(round(y1 / scale)),
                    int(round(x2 / scale)),
                    int(round(y2 / scale)),
                    sc,
                )
            )

        # 2x2 overlapping tile pass catches tiny ~25-40px faces printed on product boxes
        # or a tiny corner brand-ambassador cutout beside a main subject (e.g. baby scale).
        if enable_tile_pass and len(found) <= 1 and w >= 380 and h >= 380:
            mx, my = int(w * 0.56), int(h * 0.56)
            sx, sy = max(0, w - mx), max(0, h - my)
            tiles = [
                (0, 0, mx, my),
                (sx, 0, w, my),
                (0, sy, mx, h),
                (sx, sy, w, h),
            ]
            tile_min_sc = max(self.score_thr, 0.62)
            for tx1, ty1, tx2, ty2 in tiles:
                crop = img_bgr[ty1:ty2, tx1:tx2]
                ch, cw = crop.shape[:2]
                up = 1.4 if max(ch, cw) <= 500 else 1.0
                if up > 1.0:
                    crop_in = cv2.resize(
                        crop,
                        (int(round(cw * up)), int(round(ch * up))),
                        interpolation=cv2.INTER_CUBIC,
                    )
                else:
                    crop_in = crop
                for fx1, fy1, fx2, fy2, sc in self._run_single(crop_in, tile_min_sc):
                    found.append(
                        (
                            tx1 + int(round(fx1 / up)),
                            ty1 + int(round(fy1 / up)),
                            tx1 + int(round(fx2 / up)),
                            ty1 + int(round(fy2 / up)),
                            sc,
                        )
                    )

        if not found:
            return []

        # Deduplicate overlapping face boxes across tiles
        found.sort(key=lambda t: t[4], reverse=True)
        merged: List[Tuple[int, int, int, int, float]] = []
        for cand in found:
            if all(box_iou(cand[:4], m[:4]) < 0.45 for m in merged):
                merged.append(cand)
        return merged


class OpenClipWomanClassifier:
    """Zero-shot SigLIP/CLIP classifier on cropped person/face regions."""

    def __init__(
        self,
        model_name: str = "ViT-B-16-SigLIP-256",
        pretrained: str = "webli",
        temperature: float = 42.0,
        intra_threads: int = 2,
    ):
        import open_clip
        import torch

        torch.set_num_threads(max(1, intra_threads))
        self.torch = torch
        self.temperature = float(temperature)
        self.group_names = list(PROMPT_GROUPS.keys())

        attempts = [(model_name, pretrained)]
        if (model_name, pretrained) != ("ViT-B-32", "laion2b_s34b_b79k"):
            attempts.append(("ViT-B-32", "laion2b_s34b_b79k"))
        if (model_name, pretrained) != ("ViT-B-32", "openai"):
            attempts.append(("ViT-B-32", "openai"))

        last_err: Optional[Exception] = None
        model = None
        preprocess = None
        loaded_name = ""
        for mname, mpre in attempts:
            try:
                print(f"[clip] Loading {mname} ({mpre}) ...", flush=True)
                model, _, preprocess = open_clip.create_model_and_transforms(mname, pretrained=mpre)
                model.eval()
                tokenizer = open_clip.get_tokenizer(mname)
                loaded_name = f"{mname}:{mpre}"
                break
            except Exception as exc:
                print(f"[clip] Failed {mname} ({mpre}): {exc}", flush=True)
                last_err = exc

        if model is None or preprocess is None:
            raise RuntimeError(f"Could not load any CLIP/SigLIP model: {last_err}")

        self.model = model
        self.preprocess = preprocess
        self.loaded_name = loaded_name

        # Build L2-normalized prototype text embedding per semantic group
        protos = []
        with torch.no_grad():
            for g in self.group_names:
                toks = tokenizer(PROMPT_GROUPS[g])
                tf = model.encode_text(toks)
                tf = tf / tf.norm(dim=-1, keepdim=True).clamp(min=1e-6)
                proto = tf.mean(dim=0)
                proto = proto / proto.norm().clamp(min=1e-6)
                protos.append(proto)
        self.text_protos = torch.stack(protos, dim=0)  # (G, D)
        print(f"[clip] Ready: {self.loaded_name} (temp={self.temperature})", flush=True)

    def classify_crops(self, crops_bgr: Sequence[np.ndarray]) -> List[Dict[str, float]]:
        if not crops_bgr:
            return []
        torch = self.torch
        tensors = []
        for c in crops_bgr:
            rgb = cv2.cvtColor(c, cv2.COLOR_BGR2RGB)
            pil = Image.fromarray(rgb)
            tensors.append(self.preprocess(pil))
        batch = torch.stack(tensors, dim=0)
        with torch.no_grad():
            imf = self.model.encode_image(batch)
            imf = imf / imf.norm(dim=-1, keepdim=True).clamp(min=1e-6)
            cos = imf @ self.text_protos.T  # (B, G)
            probs = torch.softmax(cos * self.temperature, dim=-1).cpu().numpy()

        out: List[Dict[str, float]] = []
        for row in probs:
            out.append({g: float(row[i]) for i, g in enumerate(self.group_names)})
        return out


class WomanDetectorEngine:
    """Combines YOLO11n person detector + YuNet face detector + cropped SigLIP/CLIP classifier."""

    def __init__(
        self,
        model_dir: str,
        clip_model: str = "ViT-B-16-SigLIP-256",
        clip_pretrained: str = "webli",
        clip_temp: float = 42.0,
        yolo_conf: float = 0.18,
        yunet_conf: float = 0.55,
        enable_clip: bool = True,
        intra_threads: int = 2,
    ):
        self.yolo_conf = yolo_conf
        self.yunet_conf = yunet_conf

        self.yolo: Optional[YoloPersonDetector] = None
        yolo_path = ensure_model_file("yolo11n.onnx", model_dir, min_bytes=1_000_000)
        if yolo_path:
            self.yolo = YoloPersonDetector(yolo_path, intra_threads=intra_threads)
            print(f"[woman] YOLO person detector loaded: {yolo_path}", flush=True)
        else:
            print("[woman] WARNING: yolo11n.onnx unavailable!", flush=True)

        self.yunet: Optional[YuNetFaceDetector] = None
        yunet_path = ensure_model_file("face_detection_yunet_2023mar.onnx", model_dir, min_bytes=50_000)
        if yunet_path:
            self.yunet = YuNetFaceDetector(yunet_path, score_thr=yunet_conf)
            print(f"[woman] YuNet face detector loaded: {yunet_path}", flush=True)
        else:
            print("[woman] WARNING: YuNet face detector unavailable!", flush=True)

        self.clip: Optional[OpenClipWomanClassifier] = None
        if enable_clip:
            self.clip = OpenClipWomanClassifier(
                model_name=clip_model,
                pretrained=clip_pretrained,
                temperature=clip_temp,
                intra_threads=intra_threads,
            )

    @staticmethod
    def _expand_person_crop(
        img_bgr: np.ndarray, box: Tuple[int, int, int, int], margin: float = 0.08
    ) -> np.ndarray:
        h, w = img_bgr.shape[:2]
        x1, y1, x2, y2 = box
        bw, bh = max(1, x2 - x1), max(1, y2 - y1)
        nx1 = max(0, int(x1 - bw * margin))
        ny1 = max(0, int(y1 - bh * margin))
        nx2 = min(w, int(x2 + bw * margin))
        ny2 = min(h, int(y2 + bh * margin))
        return img_bgr[ny1:ny2, nx1:nx2]

    @staticmethod
    def _expand_face_crop(
        img_bgr: np.ndarray, box: Tuple[int, int, int, int]
    ) -> np.ndarray:
        """Expand face box to include hair, forehead, neck & shoulders for better age/gender context."""
        h, w = img_bgr.shape[:2]
        x1, y1, x2, y2 = box
        fw, fh = max(1, x2 - x1), max(1, y2 - y1)
        nx1 = max(0, int(x1 - fw * 0.80))
        ny1 = max(0, int(y1 - fh * 0.65))
        nx2 = min(w, int(x2 + fw * 0.80))
        ny2 = min(h, int(y2 + fh * 1.40))
        crop = img_bgr[ny1:ny2, nx1:nx2]
        if crop.shape[0] < 64 or crop.shape[1] < 64:
            scale = max(64.0 / max(1, crop.shape[0]), 64.0 / max(1, crop.shape[1]))
            crop = cv2.resize(
                crop,
                (max(1, int(round(crop.shape[1] * scale))), max(1, int(round(crop.shape[0] * scale)))),
                interpolation=cv2.INTER_CUBIC,
            )
        return crop

    def scan_slices(
        self,
        slices_bgr: Sequence[np.ndarray],
        high_thr: float = 0.30,
        maybe_thr: float = 0.22,
        max_crops: int = 12,
    ) -> Dict[str, Any]:
        # Each candidate: (priority_score, source, det_conf, crop_bgr)
        candidates: List[Tuple[float, str, float, np.ndarray]] = []
        person_count = 0
        face_count = 0
        saw_yolo = False
        saw_yunet = False

        for sl in slices_bgr:
            sh, sw = sl.shape[:2]
            sl_area = float(max(1, sh * sw))
            p_boxes = self.yolo.detect_persons(sl, conf_thr=self.yolo_conf) if self.yolo else []
            f_boxes = self.yunet.detect_faces(sl, enable_tile_pass=True) if self.yunet else []
            if p_boxes:
                saw_yolo = True
                person_count += len(p_boxes)
            if f_boxes:
                saw_yunet = True
                face_count += len(f_boxes)

            for x1, y1, x2, y2, sc in p_boxes:
                crop = self._expand_person_crop(sl, (x1, y1, x2, y2), margin=0.08)
                if crop.size == 0:
                    continue
                area_ratio = ((x2 - x1) * (y2 - y1)) / sl_area
                prio = sc + 0.15 * min(1.0, area_ratio * 4.0)
                candidates.append((prio, "yolo", sc, crop))

            for x1, y1, x2, y2, sc in f_boxes:
                crop = self._expand_face_crop(sl, (x1, y1, x2, y2))
                if crop.size == 0:
                    continue
                # Give strong priority to face crops so tiny peeking faces on boxes aren't evicted
                candidates.append((sc + 0.25, "yunet", sc, crop))

        if saw_yolo and saw_yunet:
            detected_by = "yolo+yunet"
        elif saw_yolo:
            detected_by = "yolo"
        elif saw_yunet:
            detected_by = "yunet"
        else:
            detected_by = "none"

        if not candidates:
            return {
                "has_person": False,
                "person_count": 0,
                "face_count": 0,
                "detected_by": "none",
                "has_woman": "false",
                "woman_score": 0.0,
                "child_girl_score": 0.0,
                "person_label": "no_person",
            }

        # Keep top `max_crops` balancing YOLO and YuNet
        candidates.sort(key=lambda c: c[0], reverse=True)
        selected = candidates[:max_crops]

        if self.clip is None:
            # Detector-only fallback mode (e.g. offline unit testing without CLIP weights)
            top_conf = max(c[2] for c in selected)
            return {
                "has_person": True,
                "person_count": person_count,
                "face_count": face_count,
                "detected_by": detected_by,
                "has_woman": "maybe",
                "woman_score": round(min(0.49, top_conf * 0.5), 4),
                "child_girl_score": 0.0,
                "person_label": "person_unclassified",
            }

        probs_list = self.clip.classify_crops([c[3] for c in selected])

        best_woman = 0.0
        best_child_girl = 0.0
        best_man = 0.0
        best_child_boy = 0.0
        any_real_human = False

        for (_, src, det_conf, _), pr in zip(selected, probs_list):
            p_w = pr["woman"]
            p_g = pr["child_girl"]
            p_m = pr["man"]
            p_b = pr["child_boy"]
            p_nh = pr["non_human"]
            p_human = max(1e-6, p_w + p_g + p_m + p_b)
            p_w_cond = p_w / p_human

            # Strong face detection with surrounding product clutter (e.g. tiny box-printed face)
            if src == "yunet" and det_conf >= 0.72 and p_nh < 0.85:
                any_real_human = True
                yunet_cap = max(0.38, maybe_thr + 0.08)
                eff_w = max(p_w, min(yunet_cap, p_w_cond * 0.55) if p_w_cond >= 0.55 else p_w)
                best_woman = max(best_woman, eff_w)
                best_child_girl = max(best_child_girl, p_g)
                best_man = max(best_man, p_m)
                best_child_boy = max(best_child_boy, p_b)
                continue

            # Ignore clear non-human false positives (toys, appliances, cartoons, mannequins)
            if p_nh >= 0.62 and det_conf < 0.55:
                continue
            if p_nh >= 0.78:
                continue

            any_real_human = True
            best_woman = max(best_woman, p_w)
            best_child_girl = max(best_child_girl, p_g)
            best_man = max(best_man, p_m)
            best_child_boy = max(best_child_boy, p_b)

        if best_woman >= high_thr:
            has_woman = "true"
            person_label = "woman"
        elif best_woman >= maybe_thr:
            # If overwhelmingly a young girl child with low adult-woman edge, categorize child_girl
            if best_child_girl >= 0.55 and best_woman < 0.36 and (best_child_girl - best_woman) >= 0.22:
                has_woman = "child_girl"
                person_label = "child_girl"
            else:
                has_woman = "maybe"
                person_label = "maybe_woman"
        elif best_child_girl >= 0.42 and best_child_girl >= best_man and best_child_girl >= best_child_boy:
            has_woman = "child_girl"
            person_label = "child_girl"
        elif any_real_human:
            has_woman = "false"
            if best_man >= best_child_boy:
                person_label = "man"
            else:
                person_label = "child_boy"
        else:
            has_woman = "false"
            person_label = "no_person"

        return {
            "has_person": any_real_human,
            "person_count": person_count,
            "face_count": face_count,
            "detected_by": detected_by,
            "has_woman": has_woman,
            "woman_score": round(best_woman, 4),
            "child_girl_score": round(best_child_girl, 4),
            "person_label": person_label,
        }


# ---------------------------------------------------------------------------
# Subcommand: prepare (Shortcuts 1, 2, 3, 4)
# ---------------------------------------------------------------------------


def load_cleaning_report(path: str) -> Dict[str, Dict[str, str]]:
    """Index output/cleaning_report.csv by canonicalized Original URL."""
    out: Dict[str, Dict[str, str]] = {}
    if not path or not os.path.isfile(path):
        return out
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            orig = (r.get("Original URL") or "").strip()
            if not orig:
                continue
            canon = canonicalize_url(orig)
            status = (r.get("Status") or "").strip().lower()
            if status not in ("cleaned", "no_chinese"):
                continue
            prev = out.get(canon)
            # Prefer `cleaned` record if duplicate variants disagree
            if prev is None or (prev["status"] != "cleaned" and status == "cleaned"):
                out[canon] = {
                    "status": status,
                    "final_url": (r.get("Final URL (jsDelivr if modified)") or "").strip(),
                    "erased_text": (r.get("Erased Chinese Text") or "").strip(),
                }
    return out


def load_known_women(path: str) -> Dict[str, Dict[str, str]]:
    """Index data/known_women_links.csv by canonical URL."""
    out: Dict[str, Dict[str, str]] = {}
    if not path or not os.path.isfile(path):
        return out
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            canon = canonicalize_url(r.get("canonical_url") or r.get("original_url") or r.get("listed_url") or "")
            if not canon:
                continue
            cat = (r.get("category") or "woman").strip().lower()
            out[canon] = {
                "category": cat,
                "index": (r.get("index") or "").strip(),
                "local_cleaned_file": (r.get("local_cleaned_file") or "").strip(),
            }
    return out


def cmd_prepare(args: argparse.Namespace) -> None:
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    cleaning_map = load_cleaning_report(args.cleaning_report)
    known_map = load_known_women(args.known_women)

    with open(args.input, "r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if not reader.fieldnames or "file name" not in reader.fieldnames or "img link" not in reader.fieldnames:
            raise SystemExit(f"Input CSV must contain columns 'file name' and 'img link'. Found: {reader.fieldnames}")
        raw_rows = list(reader)

    if args.max_images and args.max_images > 0:
        raw_rows = raw_rows[: args.max_images]

    # Shortcut 3: Group by canonical_url while preserving exact original row order
    canon_order: List[str] = []
    canon_groups: Dict[str, List[Tuple[int, str, str]]] = {}
    manifest_rows: List[Dict[str, Any]] = []

    for row_id, r in enumerate(raw_rows, start=1):
        fn = (r.get("file name") or "").strip()
        link = (r.get("img link") or "").strip()
        canon = canonicalize_url(link)
        is_alias = canon in canon_groups
        if not is_alias:
            canon_order.append(canon)
            canon_groups[canon] = []
        canon_groups[canon].append((row_id, fn, link))
        manifest_rows.append(
            {
                "row_id": row_id,
                "file name": fn,
                "img link": link,
                "canonical_url": canon,
                "is_dedup_alias": bool_str(is_alias),
            }
        )

    rows_path = out_dir / "manifest_rows.csv"
    with open(rows_path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["row_id", "file name", "img link", "canonical_url", "is_dedup_alias"])
        w.writeheader()
        w.writerows(manifest_rows)

    stats = collections.Counter()
    tasks: List[Dict[str, Any]] = []

    for tid, canon in enumerate(canon_order):
        grp = canon_groups[canon]
        raw_urls = [u for _, _, u in grp]
        primary_url, fallbacks = choose_primary_and_fallbacks(canon, raw_urls)
        cat, uw, uh = classify_url_category(canon)
        stats[f"cat_{cat}"] += 1

        cr = cleaning_map.get(canon)
        kw = known_map.get(canon)

        # Default task flags
        needs_ocr = True
        needs_korean_only = False
        needs_woman = True

        c_has_chinese = ""
        c_has_hanzi = ""
        c_has_korean = ""
        c_scripts = ""
        c_ch_cnt = "0"
        c_han_cnt = "0"
        c_ko_cnt = "0"
        c_ch_txt = ""
        c_ko_txt = ""
        c_ch_src = ""
        cleaned_url = ""
        local_cleaned = kw["local_cleaned_file"] if kw else ""

        c_has_woman = ""
        c_w_score = ""
        c_g_score = ""
        c_p_label = ""
        c_w_src = ""
        c_det_by = ""

        # Shortcut 2: Skip tiny UI icons & animated GIF
        if cat in ("ui_icon", "gif_icon"):
            needs_ocr = False
            needs_woman = False
            c_has_chinese = "skipped"
            c_has_hanzi = "skipped"
            c_has_korean = "skipped"
            c_scripts = "skipped"
            c_ch_src = f"skipped_{cat}"
            c_has_woman = "skipped"
            c_w_score = "0.0"
            c_g_score = "0.0"
            c_p_label = cat
            c_w_src = f"skipped_{cat}"
            c_det_by = "none"
            stats["shortcut2_skipped"] += 1
        else:
            # Thin horizontal banner (<60px height/width) still gets OCR, skips woman scan
            if cat == "ui_banner" and uw and uh and min(int(uw), int(uh)) < 60:
                needs_woman = False
                c_has_woman = "false"
                c_w_score = "0.0"
                c_g_score = "0.0"
                c_p_label = "ui_banner"
                c_w_src = "skipped_thin_banner"
                c_det_by = "none"

            # Shortcut 1: Reuse cleaning_report.csv
            if cr is not None:
                stats["shortcut1_ocr_cached"] += 1
                if cr["status"] == "cleaned":
                    needs_ocr = False
                    txt = cr["erased_text"]
                    han_n = len(HAN_RE.findall(txt))
                    ko_n = len(HANGUL_RE.findall(txt))
                    c_has_chinese = "true"
                    c_has_hanzi = "true"
                    c_has_korean = bool_str(ko_n > 0)
                    c_scripts = "chinese+korean" if ko_n > 0 else "chinese"
                    c_han_cnt = str(han_n)
                    c_ko_cnt = str(ko_n)
                    c_ch_cnt = str(han_n + ko_n)
                    c_ch_txt = truncate_text(txt, 420)
                    c_ch_src = "cleaning_report"
                    cleaned_url = cr["final_url"]
                    m_loc = re.search(r"(img_[a-f0-9]+\.webp)", cleaned_url)
                    if m_loc and not local_cleaned:
                        cand_loc = f"cleaned-images/{m_loc.group(1)}"
                        if os.path.isfile(cand_loc):
                            local_cleaned = cand_loc
                    stats["shortcut1_cleaned"] += 1
                else:
                    # `no_chinese` in previous report (Korean wasn't scanned then)
                    if args.recheck_korean_on_cached:
                        needs_ocr = True
                        needs_korean_only = True
                        stats["shortcut1_recheck_korean"] += 1
                    else:
                        needs_ocr = False
                    c_has_chinese = "false"
                    c_has_hanzi = "false"
                    c_has_korean = "false"
                    c_scripts = "none"
                    c_ch_src = "cleaning_report"
                    stats["shortcut1_no_chinese"] += 1

            # Shortcut 4: Reuse known_women_links.csv (+ optionally skip remaining 795 prev-checked URLs)
            if kw is not None:
                needs_woman = False
                if kw["category"] == "woman":
                    c_has_woman = "true"
                    c_w_score = "1.0"
                    c_g_score = "0.0"
                    c_p_label = "woman"
                    c_w_src = f"known_women_list:#{kw['index']}"
                    c_det_by = "prev_verified"
                    stats["shortcut4_known_woman"] += 1
                else:
                    c_has_woman = "child_girl"
                    c_w_score = "0.0"
                    c_g_score = "1.0"
                    c_p_label = "child_girl"
                    c_w_src = f"known_women_list:#{kw['index']}"
                    c_det_by = "prev_verified"
                    stats["shortcut4_known_child_girl"] += 1
            elif cr is not None and args.skip_prev_checked_women:
                needs_woman = False
                c_has_woman = "false"
                c_w_score = "0.0"
                c_g_score = "0.0"
                c_p_label = "no_person"
                c_w_src = "prev_checked_cleaning_report"
                c_det_by = "prev_verified"
                stats["shortcut4_prev_checked_no_woman"] += 1

        if needs_ocr:
            stats["to_scan_ocr"] += 1
        if needs_woman:
            stats["to_scan_woman"] += 1
        if needs_ocr or needs_woman:
            stats["to_download_total"] += 1

        tasks.append(
            {
                "task_id": tid,
                "canonical_url": canon,
                "primary_url": primary_url,
                "fallback_urls": json.dumps(fallbacks, ensure_ascii=False),
                "row_count": len(grp),
                "sample_file_name": grp[0][1],
                "url_category": cat,
                "url_width": uw,
                "url_height": uh,
                "needs_ocr": bool_str(needs_ocr),
                "needs_korean_only": bool_str(needs_korean_only),
                "needs_woman_scan": bool_str(needs_woman),
                "cached_has_chinese": c_has_chinese,
                "cached_has_hanzi": c_has_hanzi,
                "cached_has_korean": c_has_korean,
                "cached_cjk_scripts": c_scripts,
                "cached_chinese_char_count": c_ch_cnt,
                "cached_hanzi_char_count": c_han_cnt,
                "cached_korean_char_count": c_ko_cnt,
                "cached_chinese_text": c_ch_txt,
                "cached_korean_text": c_ko_txt,
                "cached_chinese_source": c_ch_src,
                "cleaned_jsdelivr_url": cleaned_url,
                "cached_has_woman": c_has_woman,
                "cached_woman_score": c_w_score,
                "cached_child_girl_score": c_g_score,
                "cached_person_label": c_p_label,
                "cached_woman_source": c_w_src,
                "cached_detected_by": c_det_by,
                "local_cleaned_file": local_cleaned,
            }
        )

    tasks_path = out_dir / "manifest_tasks.csv"
    with open(tasks_path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=TASK_FIELDS)
        w.writeheader()
        w.writerows(tasks)

    summary = {
        "input_rows": len(raw_rows),
        "unique_canonical_urls": len(tasks),
        "shortcut3_dedup_saved": len(raw_rows) - len(tasks),
        "skip_prev_checked_women": bool(args.skip_prev_checked_women),
        "recheck_korean_on_cached": bool(args.recheck_korean_on_cached),
        **dict(stats),
    }
    (out_dir / "prepare_stats.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")

    print("=== PREPARE SUMMARY ===")
    for k, v in summary.items():
        print(f"  {k}: {v}")


# ---------------------------------------------------------------------------
# Subcommand: shard (threaded HTTP prefetch + single-process CPU inference)
# ---------------------------------------------------------------------------


def build_cached_result(task: Dict[str, str], status: str = "cached") -> Dict[str, Any]:
    hw = task["cached_has_woman"] or "false"
    return {
        "canonical_url": task["canonical_url"],
        "url_category": task["url_category"],
        "width": task["url_width"],
        "height": task["url_height"],
        "slices_scanned": "0",
        "has_person": bool_str(hw in ("true", "maybe", "child_girl")),
        "person_count": "1" if hw in ("true", "child_girl") else "0",
        "face_count": "0",
        "detected_by": task["cached_detected_by"] or "none",
        "has_woman": hw,
        "woman_score": task["cached_woman_score"] or "0.0",
        "child_girl_score": task["cached_child_girl_score"] or "0.0",
        "person_label": task["cached_person_label"] or "no_person",
        "woman_source": task["cached_woman_source"] or "cached",
        "has_chinese": task["cached_has_chinese"] or "false",
        "has_hanzi": task["cached_has_hanzi"] or "false",
        "has_korean": task["cached_has_korean"] or "false",
        "cjk_scripts": task["cached_cjk_scripts"] or "none",
        "chinese_char_count": task["cached_chinese_char_count"] or "0",
        "hanzi_char_count": task["cached_hanzi_char_count"] or "0",
        "korean_char_count": task["cached_korean_char_count"] or "0",
        "chinese_text": task["cached_chinese_text"] or "",
        "korean_text": task["cached_korean_text"] or "",
        "chinese_source": task["cached_chinese_source"] or "cached",
        "cleaned_jsdelivr_url": task["cleaned_jsdelivr_url"] or "",
        "status": status,
        "error": "",
    }


def load_local_or_download(
    sess: requests.Session,
    task: Dict[str, str],
    timeout: float,
) -> Tuple[Optional[np.ndarray], str]:
    """If only woman scan is needed and local cleaned WebP exists in repo, read locally (0 network!)."""
    loc = (task.get("local_cleaned_file") or "").strip()
    needs_ocr = task.get("needs_ocr") == "true"
    if not needs_ocr and loc and os.path.isfile(loc):
        img = cv2.imread(loc)
        if img is not None and img.size > 0:
            return img, ""
    fallbacks = json.loads(task.get("fallback_urls") or "[]")
    return download_image(sess, task["primary_url"], fallbacks, timeout=timeout)


def process_loaded_task(
    task: Dict[str, str],
    img_bgr: Optional[np.ndarray],
    dl_err: str,
    ocr_engine: Optional[CjkOcrEngine],
    woman_engine: Optional[WomanDetectorEngine],
    high_thr: float,
    maybe_thr: float,
) -> Dict[str, Any]:
    needs_ocr = task["needs_ocr"] == "true"
    needs_ko_only = task["needs_korean_only"] == "true"
    needs_woman = task["needs_woman_scan"] == "true"

    if img_bgr is None:
        res = build_cached_result(task, status="download_error")
        if needs_ocr:
            res["has_chinese"] = "error" if not needs_ko_only else (task["cached_has_chinese"] or "error")
            res["chinese_source"] = "download_error"
        if needs_woman:
            res["has_woman"] = "error"
            res["woman_source"] = "download_error"
        res["error"] = dl_err or "download_failed"
        return res

    h, w = img_bgr.shape[:2]
    res = build_cached_result(task, status="ok")
    res["width"] = str(w)
    res["height"] = str(h)

    # Runtime tiny-image safety guard (Shortcut 2 extended to images without size in URL)
    if w < 100 and h < 100:
        res["url_category"] = "tiny_image"
        res["status"] = "skipped_tiny"
        if needs_ocr:
            res["has_chinese"] = "skipped"
            res["has_hanzi"] = "skipped"
            res["has_korean"] = "skipped"
            res["cjk_scripts"] = "skipped"
            res["chinese_source"] = "skipped_tiny_image"
        if needs_woman:
            res["has_woman"] = "skipped"
            res["woman_score"] = "0.0"
            res["child_girl_score"] = "0.0"
            res["person_label"] = "tiny_image"
            res["woman_source"] = "skipped_tiny_image"
        return res

    slices = slice_tall_image(img_bgr)
    res["slices_scanned"] = str(len(slices))

    # OCR (Chinese + Korean -> BOTH set has_chinese = true)
    if needs_ocr and ocr_engine is not None:
        try:
            o = ocr_engine.scan_slices(slices, korean_only=needs_ko_only)
            if needs_ko_only:
                if o["has_korean"]:
                    res["has_chinese"] = "true"
                    res["has_hanzi"] = task["cached_has_hanzi"] or "false"
                    res["has_korean"] = "true"
                    res["cjk_scripts"] = "korean"
                    res["korean_char_count"] = str(o["korean_char_count"])
                    res["chinese_char_count"] = str(o["korean_char_count"])
                    res["korean_text"] = o["korean_text"]
                    res["chinese_text"] = o["chinese_text"]
                    res["chinese_source"] = "cleaning_report+korean_ocr"
                else:
                    res["chinese_source"] = "cleaning_report+korean_ocr"
            else:
                res["has_chinese"] = bool_str(o["has_chinese"])
                res["has_hanzi"] = bool_str(o["has_hanzi"])
                res["has_korean"] = bool_str(o["has_korean"])
                res["cjk_scripts"] = o["cjk_scripts"]
                res["chinese_char_count"] = str(o["chinese_char_count"])
                res["hanzi_char_count"] = str(o["hanzi_char_count"])
                res["korean_char_count"] = str(o["korean_char_count"])
                res["chinese_text"] = o["chinese_text"]
                res["korean_text"] = o["korean_text"]
                res["chinese_source"] = "rapidocr_cjk"
        except Exception as exc:
            res["has_chinese"] = "error"
            res["chinese_source"] = "ocr_error"
            res["status"] = "partial_error"
            res["error"] = f"ocr:{type(exc).__name__}:{str(exc)[:120]}"

    # Woman detection
    if needs_woman and woman_engine is not None:
        try:
            wr = woman_engine.scan_slices(slices, high_thr=high_thr, maybe_thr=maybe_thr)
            res["has_person"] = bool_str(wr["has_person"])
            res["person_count"] = str(wr["person_count"])
            res["face_count"] = str(wr["face_count"])
            res["detected_by"] = wr["detected_by"]
            res["has_woman"] = wr["has_woman"]
            res["woman_score"] = f"{wr['woman_score']:.4f}"
            res["child_girl_score"] = f"{wr['child_girl_score']:.4f}"
            res["person_label"] = wr["person_label"]
            res["woman_source"] = "yolo_yunet_clip" if woman_engine.clip else "yolo_yunet_only"
        except Exception as exc:
            res["has_woman"] = "error"
            res["woman_source"] = "woman_error"
            res["status"] = "partial_error"
            err_msg = f"woman:{type(exc).__name__}:{str(exc)[:120]}"
            res["error"] = (res["error"] + "; " + err_msg).strip("; ")

    return res


def cmd_shard(args: argparse.Namespace) -> None:
    _ensure_vision_imports()
    if args.shard_index < 0 or args.shard_index >= args.num_shards:
        raise SystemExit(f"shard-index {args.shard_index} out of range [0, {args.num_shards})")

    with open(args.tasks, "r", encoding="utf-8-sig", newline="") as f:
        all_tasks = list(csv.DictReader(f))

    # Interleaved modulo sharding distributes cached/skipped/product rows evenly across shards
    my_tasks = [t for i, t in enumerate(all_tasks) if (i % args.num_shards) == args.shard_index]

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    done_map: Dict[str, Dict[str, str]] = {}
    if args.resume and out_path.is_file():
        with open(out_path, "r", encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                st = (r.get("status") or "").strip()
                if st in ("ok", "cached", "skipped_icon", "skipped_tiny"):
                    done_map[r["canonical_url"]] = r
        print(f"[shard {args.shard_index}] Resuming: {len(done_map)} completed rows kept.", flush=True)

    pending = [t for t in my_tasks if t["canonical_url"] not in done_map]
    active_download = [t for t in pending if t["needs_ocr"] == "true" or t["needs_woman_scan"] == "true"]
    cached_only = [t for t in pending if t["needs_ocr"] != "true" and t["needs_woman_scan"] != "true"]

    print(
        f"[shard {args.shard_index}/{args.num_shards}] assigned={len(my_tasks)} "
        f"already_done={len(done_map)} cached_only={len(cached_only)} to_scan={len(active_download)}",
        flush=True,
    )

    need_any_ocr = any(t["needs_ocr"] == "true" for t in active_download)
    need_any_woman = any(t["needs_woman_scan"] == "true" for t in active_download)
    cpu_threads = args.cpu_threads or min(4, max(1, os.cpu_count() or 2))

    ocr_engine = (
        CjkOcrEngine(args.model_dir, enable_korean=(not args.no_korean), intra_threads=cpu_threads)
        if need_any_ocr
        else None
    )
    woman_engine = (
        WomanDetectorEngine(
            model_dir=args.model_dir,
            clip_model=args.clip_model,
            clip_pretrained=args.clip_pretrained,
            clip_temp=args.clip_temp,
            yolo_conf=args.yolo_conf,
            yunet_conf=args.yunet_conf,
            enable_clip=(not args.no_clip),
            intra_threads=cpu_threads,
        )
        if need_any_woman
        else None
    )

    tmp_out = out_path.with_suffix(".csv.tmp")
    start_time = time.time()
    written = 0

    try:
        with open(tmp_out, "w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=SHARD_RESULT_FIELDS)
            writer.writeheader()

            # Re-emit previously completed rows
            for r in done_map.values():
                writer.writerow({k: r.get(k, "") for k in SHARD_RESULT_FIELDS})
                written += 1

            # Emit pure cached/skipped rows immediately
            for t in cached_only:
                st = "skipped_icon" if t["url_category"] in ("ui_icon", "gif_icon") else "cached"
                writer.writerow(build_cached_result(t, status=st))
                written += 1
            f.flush()

            # Bounded background HTTP prefetch + sequential CPU inference (low RAM, thread-safe)
            if active_download:
                sess = make_http_session(retries=3, pool_size=max(8, args.download_workers * 2))
                prefetch_cap = max(8, args.download_workers * 3)
                task_iter = iter(active_download)
                in_flight: collections.deque[Tuple[Dict[str, str], concurrent.futures.Future]] = collections.deque()

                with concurrent.futures.ThreadPoolExecutor(max_workers=args.download_workers) as pool:
                    for _ in range(min(prefetch_cap, len(active_download))):
                        nxt = next(task_iter, None)
                        if nxt is None:
                            break
                        in_flight.append((nxt, pool.submit(load_local_or_download, sess, nxt, args.timeout)))

                    pbar = tqdm(
                        total=len(active_download),
                        desc=f"shard-{args.shard_index}",
                        disable=bool(os.environ.get("CI")),
                    )
                    processed = 0
                    while in_flight:
                        task, fut = in_flight.popleft()
                        nxt = next(task_iter, None)
                        if nxt is not None:
                            in_flight.append((nxt, pool.submit(load_local_or_download, sess, nxt, args.timeout)))

                        try:
                            img_bgr, dl_err = fut.result()
                        except Exception as exc:
                            img_bgr, dl_err = None, f"future_err:{type(exc).__name__}"

                        row_res = process_loaded_task(
                            task=task,
                            img_bgr=img_bgr,
                            dl_err=dl_err,
                            ocr_engine=ocr_engine,
                            woman_engine=woman_engine,
                            high_thr=args.woman_high_threshold,
                            maybe_thr=args.woman_maybe_threshold,
                        )
                        writer.writerow(row_res)
                        written += 1
                        processed += 1
                        pbar.update(1)

                        if processed % 25 == 0 or processed == len(active_download):
                            f.flush()
                        if os.environ.get("CI") and (processed % 100 == 0 or processed == len(active_download)):
                            elapsed = time.time() - start_time
                            rate = processed / max(0.1, elapsed)
                            eta = (len(active_download) - processed) / max(0.01, rate)
                            print(
                                f"[shard {args.shard_index}] {processed}/{len(active_download)} "
                                f"({rate:.2f} img/s, ETA {eta / 60:.1f} min)",
                                flush=True,
                            )
                    pbar.close()
                sess.close()
    finally:
        if tmp_out.is_file() and written > 0:
            os.replace(tmp_out, out_path)

    elapsed = time.time() - start_time
    print(f"[shard {args.shard_index}] Done: {written} rows written to {out_path} in {elapsed / 60:.1f} min.", flush=True)


# ---------------------------------------------------------------------------
# Subcommand: merge (expand back to all 8,877 rows + filtered CSVs + summary)
# ---------------------------------------------------------------------------


def write_csv_bom(path: Path, fieldnames: Sequence[str], rows: Iterable[Dict[str, Any]]) -> int:
    """Write UTF-8 with BOM CSV so Excel displays Bengali/Chinese/Korean cleanly."""
    count = 0
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in fieldnames})
            count += 1
    return count


def export_report_bundle(final_rows: List[Dict[str, Any]], out_dir: Path, prepare_stats: Optional[Dict[str, Any]] = None) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)

    # 1. Master report (all original rows)
    total = write_csv_bom(out_dir / "image_scan_report.csv", FINAL_REPORT_FIELDS, final_rows)

    # 2. Filtered convenience slices
    only_woman = [r for r in final_rows if r["has_woman"] == "true"]
    maybe_woman = [r for r in final_rows if r["has_woman"] == "maybe"]
    child_girl = [r for r in final_rows if r["has_woman"] == "child_girl"]
    only_chinese = [r for r in final_rows if r["has_chinese"] == "true"]
    only_korean = [r for r in final_rows if r["has_korean"] == "true"]
    both = [r for r in final_rows if r["has_woman"] in ("true", "maybe") and r["has_chinese"] == "true"]
    flagged_any = [r for r in final_rows if r["has_woman"] in ("true", "maybe") or r["has_chinese"] == "true"]
    clean = [
        r
        for r in final_rows
        if r["has_woman"] == "false"
        and r["has_chinese"] == "false"
        and r["status"] in ("ok", "cached")
    ]
    skipped = [r for r in final_rows if r["status"] in ("skipped_icon", "skipped_tiny")]
    errors = [
        r
        for r in final_rows
        if r["status"] not in ("ok", "cached", "skipped_icon", "skipped_tiny")
    ]

    write_csv_bom(out_dir / "only_woman_links.csv", FINAL_REPORT_FIELDS, only_woman)
    write_csv_bom(out_dir / "maybe_woman_links.csv", FINAL_REPORT_FIELDS, maybe_woman)
    write_csv_bom(out_dir / "child_girl_links.csv", FINAL_REPORT_FIELDS, child_girl)
    write_csv_bom(out_dir / "only_chinese_links.csv", FINAL_REPORT_FIELDS, only_chinese)
    write_csv_bom(out_dir / "only_korean_links.csv", FINAL_REPORT_FIELDS, only_korean)
    write_csv_bom(out_dir / "both_woman_and_chinese.csv", FINAL_REPORT_FIELDS, both)
    write_csv_bom(out_dir / "flagged_any_links.csv", FINAL_REPORT_FIELDS, flagged_any)
    write_csv_bom(out_dir / "clean_links.csv", FINAL_REPORT_FIELDS, clean)
    write_csv_bom(out_dir / "errors.csv", FINAL_REPORT_FIELDS, errors)

    # 3. Summary grouped by HTML `file name`
    by_file: Dict[str, collections.Counter] = {}
    for r in final_rows:
        fn = r["file name"]
        c = by_file.setdefault(fn, collections.Counter())
        c["total"] += 1
        if r["has_woman"] == "true":
            c["woman_true"] += 1
        elif r["has_woman"] == "maybe":
            c["woman_maybe"] += 1
        elif r["has_woman"] == "child_girl":
            c["child_girl"] += 1
        if r["has_chinese"] == "true":
            c["has_chinese"] += 1
        if r["has_korean"] == "true":
            c["has_korean"] += 1
        if r["has_woman"] in ("true", "maybe") and r["has_chinese"] == "true":
            c["both"] += 1
        if r["has_woman"] in ("true", "maybe") or r["has_chinese"] == "true":
            c["flagged_any"] += 1
        if r["has_woman"] == "false" and r["has_chinese"] == "false" and r["status"] in ("ok", "cached"):
            c["clean"] += 1
        if r["status"] in ("skipped_icon", "skipped_tiny"):
            c["skipped"] += 1
        elif r["status"] not in ("ok", "cached"):
            c["errors"] += 1

    file_summary_rows = []
    for fn in sorted(by_file.keys()):
        c = by_file[fn]
        file_summary_rows.append(
            {
                "file name": fn,
                "total_links": c["total"],
                "woman_confirmed": c["woman_true"],
                "woman_maybe": c["woman_maybe"],
                "child_girl": c["child_girl"],
                "chinese_or_korean": c["has_chinese"],
                "korean_detected": c["has_korean"],
                "both_woman_and_chinese": c["both"],
                "flagged_any": c["flagged_any"],
                "clean": c["clean"],
                "skipped_icons": c["skipped"],
                "errors": c["errors"],
            }
        )
    file_summary_fields = list(file_summary_rows[0].keys()) if file_summary_rows else ["file name"]
    write_csv_bom(out_dir / "by_html_file_summary.csv", file_summary_fields, file_summary_rows)

    # 4. Markdown Summary (great for GitHub Actions $GITHUB_STEP_SUMMARY)
    prev_w = sum(1 for r in only_woman if r["detected_by"] == "prev_verified")
    ai_w = len(only_woman) - prev_w
    html_with_woman = sum(1 for c in by_file.values() if c["woman_true"] > 0 or c["woman_maybe"] > 0)
    html_with_cjk = sum(1 for c in by_file.values() if c["has_chinese"] > 0)

    lines = [
        "# ইমেজ স্ক্যান রিপোর্ট সামারি (Woman + Chinese/Korean Text)",
        "",
        "| ক্যাটাগরি | লিংক সংখ্যা | ফাইল |",
        "| :--- | ---: | :--- |",
        f"| **মোট রো (Original CSV)** | **{total}** | `image_scan_report.csv` |",
        f"| **মোট HTML ফাইল** | **{len(by_file)}** | `by_html_file_summary.csv` |",
        f"| 👩 মহিলা — নিশ্চিত (`true`) *(আগের: {prev_w}, নতুন AI: {ai_w})* | **{len(only_woman)}** | `only_woman_links.csv` |",
        f"| 🤔 মহিলা — সন্দেহজনক (`maybe`) | **{len(maybe_woman)}** | `maybe_woman_links.csv` |",
        f"| 👧 শিশু মেয়ে (`child_girl` — আলাদা) | **{len(child_girl)}** | `child_girl_links.csv` |",
        f"| 🀄 চাইনিজ / কোরিয়ান লেখা (`has_chinese=true`) | **{len(only_chinese)}** | `only_chinese_links.csv` |",
        f"| 🇰🇷 এর মধ্যে কোরিয়ান (Hangul) শনাক্ত | **{len(only_korean)}** | `only_korean_links.csv` |",
        f"| ⚠️ দুটোই আছে (মহিলা/maybe + চাইনিজ/কোরিয়ান) | **{len(both)}** | `both_woman_and_chinese.csv` |",
        f"| 🚩 যেকোনো একটি ফ্ল্যাগড | **{len(flagged_any)}** | `flagged_any_links.csv` |",
        f"| ✅ সম্পূর্ণ পরিষ্কার (`clean`) | **{len(clean)}** | `clean_links.csv` |",
        f"| ⏭️ স্কিপড ছোট আইকন / GIF | **{len(skipped)}** | *(মূল CSV-তে)* |",
        f"| ❌ এরর / ডাউনলোড ব্যর্থ | **{len(errors)}** | `errors.csv` |",
        "",
        f"- মহিলার ছবি/সন্দেহজনক আছে এমন HTML ফাইল: **{html_with_woman}** / {len(by_file)}",
        f"- চাইনিজ বা কোরিয়ান লেখা আছে এমন HTML ফাইল: **{html_with_cjk}** / {len(by_file)}",
        "",
        "> **নোট:** কোরিয়ান (Hangul) লেখাও `has_chinese = true` হিসেবে ধরা হয়েছে।",
    ]
    if prepare_stats:
        lines += [
            "",
            "## শর্টকাট পরিসংখ্যান",
            f"- **Shortcut 1 (`cleaning_report.csv` রিইউজ):** {prepare_stats.get('shortcut1_ocr_cached', 0)}টি",
            f"- **Shortcut 2 (ছোট আইকন/GIF স্কিপ):** {prepare_stats.get('shortcut2_skipped', 0)}টি",
            f"- **Shortcut 3 (URL ডুপ্লিকেট সাশ্রয়):** {prepare_stats.get('shortcut3_dedup_saved', 0)}টি",
            f"- **Shortcut 4 (আগের মহিলা লিস্ট):** {prepare_stats.get('shortcut4_known_woman', 0)} মহিলা + "
            f"{prepare_stats.get('shortcut4_known_child_girl', 0)} শিশু মেয়ে + "
            f"{prepare_stats.get('shortcut4_prev_checked_no_woman', 0)} আগে-চেক-করা পরিষ্কার",
        ]

    md_text = "\n".join(lines) + "\n"
    (out_dir / "scan_summary.md").write_text(md_text, encoding="utf-8")
    print(md_text, flush=True)


def cmd_merge(args: argparse.Namespace) -> None:
    with open(args.manifest_rows, "r", encoding="utf-8-sig", newline="") as f:
        m_rows = list(csv.DictReader(f))

    shard_files: List[str] = []
    for pattern in args.shards:
        matched = sorted(glob.glob(pattern, recursive=True))
        shard_files.extend(matched if matched else ([pattern] if os.path.isfile(pattern) else []))

    if not shard_files:
        raise SystemExit(f"No shard CSV files found matching: {args.shards}")

    results_by_canon: Dict[str, Dict[str, str]] = {}
    status_rank = {"ok": 4, "cached": 3, "skipped_icon": 3, "skipped_tiny": 3, "partial_error": 2, "download_error": 1}

    for sf in shard_files:
        with open(sf, "r", encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                canon = r["canonical_url"]
                prev = results_by_canon.get(canon)
                if prev is None or status_rank.get(r.get("status", ""), 0) >= status_rank.get(prev.get("status", ""), 0):
                    results_by_canon[canon] = r
    print(f"[merge] Loaded {len(results_by_canon)} canonical results from {len(shard_files)} shard file(s).", flush=True)

    final_rows: List[Dict[str, Any]] = []
    missing = 0
    for mr in m_rows:
        canon = mr["canonical_url"]
        res = results_by_canon.get(canon)
        if res is None:
            missing += 1
            row = {k: "" for k in FINAL_REPORT_FIELDS}
            row.update(mr)
            row["has_woman"] = "error"
            row["has_chinese"] = "error"
            row["status"] = "missing_shard_result"
            row["error"] = "shard_missing"
        else:
            row = dict(res)
            row.update(mr)
            if mr["is_dedup_alias"] == "true":
                if row.get("chinese_source") and not row["chinese_source"].endswith("(alias)"):
                    row["chinese_source"] = f"{row['chinese_source']} (alias)"
                if row.get("woman_source") and not row["woman_source"].endswith("(alias)"):
                    row["woman_source"] = f"{row['woman_source']} (alias)"
        final_rows.append(row)

    if missing:
        print(f"[merge] WARNING: {missing} rows missing from shard outputs (marked missing_shard_result).", flush=True)

    prep_stats = None
    if args.prepare_stats and os.path.isfile(args.prepare_stats):
        prep_stats = json.loads(Path(args.prepare_stats).read_text(encoding="utf-8"))

    export_report_bundle(final_rows, Path(args.out_dir), prepare_stats=prep_stats)


# ---------------------------------------------------------------------------
# Subcommand: retry-errors
# ---------------------------------------------------------------------------


def cmd_retry_errors(args: argparse.Namespace) -> None:
    _ensure_vision_imports()
    with open(args.report, "r", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))

    err_canons: Dict[str, List[str]] = {}
    for r in rows:
        st = (r.get("status") or "").strip()
        if st not in ("ok", "cached", "skipped_icon", "skipped_tiny"):
            canon = r.get("canonical_url") or canonicalize_url(r["img link"])
            err_canons.setdefault(canon, []).append(r["img link"])

    print(f"[retry-errors] Found {len(err_canons)} unique canonical URLs to retry.", flush=True)
    if not err_canons:
        export_report_bundle(rows, Path(args.out_dir))
        return

    cpu_threads = args.cpu_threads or min(4, max(1, os.cpu_count() or 2))
    ocr_engine = CjkOcrEngine(args.model_dir, enable_korean=(not args.no_korean), intra_threads=cpu_threads)
    woman_engine = WomanDetectorEngine(
        model_dir=args.model_dir,
        clip_model=args.clip_model,
        clip_pretrained=args.clip_pretrained,
        clip_temp=args.clip_temp,
        yolo_conf=args.yolo_conf,
        yunet_conf=args.yunet_conf,
        enable_clip=(not args.no_clip),
        intra_threads=cpu_threads,
    )

    sess = make_http_session(retries=4, pool_size=12)
    updated: Dict[str, Dict[str, Any]] = {}
    for i, (canon, raw_urls) in enumerate(err_canons.items(), start=1):
        primary_url, fallbacks = choose_primary_and_fallbacks(canon, raw_urls)
        cat, uw, uh = classify_url_category(canon)
        # Re-check which parts actually errored on the first matching row
        sample = next(r for r in rows if (r.get("canonical_url") or canonicalize_url(r["img link"])) == canon)
        task = {
            "canonical_url": canon,
            "primary_url": primary_url,
            "fallback_urls": json.dumps(fallbacks),
            "url_category": cat,
            "url_width": uw,
            "url_height": uh,
            "needs_ocr": bool_str(sample.get("has_chinese") in ("error", "")),
            "needs_korean_only": "false",
            "needs_woman_scan": bool_str(sample.get("has_woman") in ("error", "")),
            "cached_has_chinese": sample.get("has_chinese", ""),
            "cached_has_hanzi": sample.get("has_hanzi", ""),
            "cached_has_korean": sample.get("has_korean", ""),
            "cached_cjk_scripts": sample.get("cjk_scripts", ""),
            "cached_chinese_char_count": sample.get("chinese_char_count", "0"),
            "cached_hanzi_char_count": sample.get("hanzi_char_count", "0"),
            "cached_korean_char_count": sample.get("korean_char_count", "0"),
            "cached_chinese_text": sample.get("chinese_text", ""),
            "cached_korean_text": sample.get("korean_text", ""),
            "cached_chinese_source": sample.get("chinese_source", ""),
            "cleaned_jsdelivr_url": sample.get("cleaned_jsdelivr_url", ""),
            "cached_has_woman": sample.get("has_woman", ""),
            "cached_woman_score": sample.get("woman_score", "0.0"),
            "cached_child_girl_score": sample.get("child_girl_score", "0.0"),
            "cached_person_label": sample.get("person_label", ""),
            "cached_woman_source": sample.get("woman_source", ""),
            "cached_detected_by": sample.get("detected_by", ""),
            "local_cleaned_file": "",
        }
        img_bgr, dl_err = download_image(sess, primary_url, fallbacks, timeout=args.timeout)
        updated[canon] = process_loaded_task(
            task, img_bgr, dl_err, ocr_engine, woman_engine, args.woman_high_threshold, args.woman_maybe_threshold
        )
        if i % 25 == 0 or i == len(err_canons):
            print(f"[retry-errors] {i}/{len(err_canons)} retried", flush=True)
    sess.close()

    fixed = 0
    for r in rows:
        canon = r.get("canonical_url") or canonicalize_url(r["img link"])
        if canon in updated:
            u = updated[canon]
            if u["status"] in ("ok", "skipped_tiny"):
                fixed += 1
            for k in SHARD_RESULT_FIELDS:
                r[k] = u[k]
    print(f"[retry-errors] Fixed {fixed} row(s).", flush=True)
    export_report_bundle(rows, Path(args.out_dir))


# ---------------------------------------------------------------------------
# Subcommand: benchmark (evaluate on local cleaned-images/ ground truth!)
# ---------------------------------------------------------------------------


def cmd_benchmark(args: argparse.Namespace) -> None:
    _ensure_vision_imports()
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    positives: List[Tuple[str, str, str]] = []
    pos_files = set()
    with open(args.known_women, "r", encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            lf = (r.get("local_cleaned_file") or "").strip()
            if r.get("category") == "woman" and lf and os.path.isfile(lf):
                positives.append((r["index"], r.get("product_title", ""), lf))
                pos_files.add(os.path.basename(lf))

    all_local = sorted(glob.glob(os.path.join(args.image_dir, "*.webp")))
    neg_paths = [p for p in all_local if os.path.basename(p) not in pos_files]
    if args.neg_limit > 0:
        step = max(1, len(neg_paths) // args.neg_limit)
        neg_paths = neg_paths[::step][: args.neg_limit]

    print(f"[benchmark] Positives={len(positives)}, Negatives={len(neg_paths)} (from {args.image_dir})", flush=True)

    cpu_threads = args.cpu_threads or min(4, max(1, os.cpu_count() or 2))
    woman_engine = WomanDetectorEngine(
        model_dir=args.model_dir,
        clip_model=args.clip_model,
        clip_pretrained=args.clip_pretrained,
        clip_temp=args.clip_temp,
        yolo_conf=args.yolo_conf,
        yunet_conf=args.yunet_conf,
        enable_clip=(not args.no_clip),
        intra_threads=cpu_threads,
    )
    ocr_engine = (
        CjkOcrEngine(args.model_dir, enable_korean=(not args.no_korean), intra_threads=cpu_threads)
        if args.test_korean_ocr
        else None
    )

    bench_rows: List[Dict[str, Any]] = []
    pos_scores: List[float] = []
    neg_scores: List[float] = []
    det_hits = collections.Counter()

    t0 = time.time()
    for idx, title, path in positives:
        img = cv2.imread(path)
        wr = woman_engine.scan_slices([img], high_thr=args.woman_high_threshold, maybe_thr=args.woman_maybe_threshold)
        pos_scores.append(wr["woman_score"])
        det_hits[wr["detected_by"]] += 1
        bench_rows.append(
            {
                "label": "woman",
                "known_index": idx,
                "file": os.path.basename(path),
                "title": title,
                "detected_by": wr["detected_by"],
                "person_count": wr["person_count"],
                "face_count": wr["face_count"],
                "has_woman": wr["has_woman"],
                "woman_score": f"{wr['woman_score']:.4f}",
                "child_girl_score": f"{wr['child_girl_score']:.4f}",
                "person_label": wr["person_label"],
            }
        )

    for i, path in enumerate(neg_paths, start=1):
        img = cv2.imread(path)
        if img is None:
            continue
        wr = woman_engine.scan_slices([img], high_thr=args.woman_high_threshold, maybe_thr=args.woman_maybe_threshold)
        neg_scores.append(wr["woman_score"])
        bench_rows.append(
            {
                "label": "not_woman",
                "known_index": "",
                "file": os.path.basename(path),
                "title": "",
                "detected_by": wr["detected_by"],
                "person_count": wr["person_count"],
                "face_count": wr["face_count"],
                "has_woman": wr["has_woman"],
                "woman_score": f"{wr['woman_score']:.4f}",
                "child_girl_score": f"{wr['child_girl_score']:.4f}",
                "person_label": wr["person_label"],
            }
        )
        if i % 50 == 0 or i == len(neg_paths):
            print(f"[benchmark] negatives {i}/{len(neg_paths)}", flush=True)

    elapsed = time.time() - t0
    write_csv_bom(out_dir / "benchmark_details.csv", list(bench_rows[0].keys()), bench_rows)

    # Korean OCR sanity check on known Kitchen-Art Korean box images
    ko_checks: List[str] = []
    if ocr_engine is not None:
        ko_samples = [
            "cleaned-images/img_8db2a4ee5556d9.webp",
            "cleaned-images/img_1f57a207634f55.webp",
            "cleaned-images/img_753a8051d32246.webp",
            "cleaned-images/img_3fe65ecc8660b0.webp",
        ]
        for kp in ko_samples:
            if os.path.isfile(kp):
                im = cv2.imread(kp)
                o = ocr_engine.scan_slices([im])
                ko_checks.append(
                    f"- `{os.path.basename(kp)}`: `has_chinese={o['has_chinese']}`, "
                    f"`has_hanzi={o['has_hanzi']}`, `has_korean={o['has_korean']}`, "
                    f"`scripts={o['cjk_scripts']}`, text=`{o['chinese_text'][:90]}`"
                )

    detected_pos = sum(1 for r in bench_rows if r["label"] == "woman" and r["detected_by"] != "none")
    md_lines = [
        "# লোকাল বেঞ্চমার্ক রিপোর্ট (`cleaned-images/`)",
        "",
        f"- **মোট পজিটিভ (নিশ্চিত মহিলা):** {len(positives)}",
        f"- **মোট নেগেটিভ নমুনা:** {len(neg_scores)}",
        f"- **সময় লেগেছে:** {elapsed:.1f}s ({(len(positives) + len(neg_scores)) / max(0.1, elapsed):.2f} img/s)",
        f"- **ডিটেক্টর (YOLO + YuNet) রিকল:** **{detected_pos}/{len(positives)}** ({dict(det_hits)})",
        f"- **CLIP মডেল:** `{woman_engine.clip.loaded_name if woman_engine.clip else 'DISABLED'}`",
        "",
        "## থ্রেশহোল্ড সুইপ (`woman_score >= T`)",
        "",
        "| Threshold `T` | TP / Total | Recall | FP / Negs | Precision | F1 |",
        "| :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    for thr in (0.20, 0.25, 0.30, 0.35, 0.40, 0.45, 0.50, 0.55, 0.60, 0.70):
        tp = sum(1 for s in pos_scores if s >= thr)
        fp = sum(1 for s in neg_scores if s >= thr)
        rec = tp / max(1, len(pos_scores))
        prec = tp / max(1, tp + fp)
        f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0
        md_lines.append(
            f"| `{thr:.2f}` | {tp}/{len(pos_scores)} | {rec * 100:.1f}% | {fp}/{len(neg_scores)} | {prec * 100:.1f}% | {f1 * 100:.1f}% |"
        )

    low_pos = sorted(
        [r for r in bench_rows if r["label"] == "woman" and float(r["woman_score"]) < args.woman_high_threshold],
        key=lambda r: float(r["woman_score"]),
    )
    if low_pos:
        md_lines += ["", f"## হাই-থ্রেশহোল্ড (`{args.woman_high_threshold}`) এর নিচের পজিটিভ ছবি"]
        for r in low_pos:
            md_lines.append(
                f"- `#{r['known_index']}` `{r['file']}` — score=`{r['woman_score']}`, "
                f"pred=`{r['has_woman']}` (`{r['person_label']}`), det=`{r['detected_by']}` | {r['title']}"
            )

    if ko_checks:
        md_lines += ["", "## কোরিয়ান + চাইনিজ OCR যাচাই (Kitchen-Art + Baby Scale)", *ko_checks]

    md_text = "\n".join(md_lines) + "\n"
    (out_dir / "benchmark_summary.md").write_text(md_text, encoding="utf-8")
    print(md_text, flush=True)


# ---------------------------------------------------------------------------
# CLI Entry Point
# ---------------------------------------------------------------------------


def add_model_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--model-dir", default=DEFAULT_MODEL_DIR, help="Directory to cache downloaded ONNX models")
    p.add_argument("--clip-model", default="ViT-B-16-SigLIP-256", help="open_clip model architecture")
    p.add_argument("--clip-pretrained", default="webli", help="open_clip pretrained tag")
    p.add_argument("--clip-temp", type=float, default=42.0, help="Softmax temperature for CLIP/SigLIP group prototypes")
    p.add_argument("--yolo-conf", type=float, default=0.18, help="YOLO person confidence threshold")
    p.add_argument("--yunet-conf", type=float, default=0.55, help="YuNet face confidence threshold")
    p.add_argument("--woman-high-threshold", type=float, default=0.30, help="Score threshold for has_woman=true")
    p.add_argument("--woman-maybe-threshold", type=float, default=0.22, help="Score threshold for has_woman=maybe")
    p.add_argument("--no-korean", action="store_true", help="Disable Korean PP-OCRv5 recognizer")
    p.add_argument("--no-clip", action="store_true", help="Disable CLIP/SigLIP (detector-only test mode)")
    p.add_argument("--cpu-threads", type=int, default=0, help="ONNX/Torch CPU intra-op threads (0=auto)")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Scan product image URLs for adult women and Chinese/Korean text.")
    sub = parser.add_subparsers(dest="command", required=True)

    # prepare
    p_prep = sub.add_parser("prepare", help="Apply Shortcuts 1–4 and create shard task manifest")
    p_prep.add_argument("--input", default="data/unique_image_links.csv")
    p_prep.add_argument("--cleaning-report", default="output/cleaning_report.csv")
    p_prep.add_argument("--known-women", default="data/known_women_links.csv")
    p_prep.add_argument("--out-dir", default="scan_work/manifest")
    p_prep.add_argument("--max-images", type=int, default=0, help="Limit input rows for quick test (0=all)")
    p_prep.add_argument(
        "--skip-prev-checked-women",
        dest="skip_prev_checked_women",
        action="store_true",
        default=True,
        help="Shortcut 4: skip woman scan for the remaining URLs in cleaning_report.csv (default: True)",
    )
    p_prep.add_argument(
        "--no-skip-prev-checked-women",
        dest="skip_prev_checked_women",
        action="store_false",
        help="Double-check woman scan on the remaining URLs from cleaning_report.csv",
    )
    p_prep.add_argument(
        "--recheck-korean-on-cached",
        action="store_true",
        default=False,
        help="Run Korean-only OCR on cached `no_chinese` URLs from cleaning_report.csv",
    )
    p_prep.set_defaults(func=cmd_prepare)

    # shard
    p_sh = sub.add_parser("shard", help="Run OCR + woman scanner on one shard")
    p_sh.add_argument("--tasks", required=True, help="Path to manifest_tasks.csv")
    p_sh.add_argument("--shard-index", type=int, default=0)
    p_sh.add_argument("--num-shards", type=int, default=1)
    p_sh.add_argument("--output", required=True, help="Output shard CSV path")
    p_sh.add_argument("--download-workers", type=int, default=8)
    p_sh.add_argument("--timeout", type=float, default=20.0)
    p_sh.add_argument("--resume", action="store_true", default=False)
    add_model_args(p_sh)
    p_sh.set_defaults(func=cmd_shard)

    # merge
    p_mg = sub.add_parser("merge", help="Merge shard CSVs into full report bundle")
    p_mg.add_argument("--manifest-rows", required=True, help="Path to manifest_rows.csv")
    p_mg.add_argument("--shards", nargs="+", required=True, help="Shard CSV paths or globs")
    p_mg.add_argument("--prepare-stats", default="", help="Optional prepare_stats.json")
    p_mg.add_argument("--out-dir", default="scan_work/results")
    p_mg.set_defaults(func=cmd_merge)

    # retry-errors
    p_rt = sub.add_parser("retry-errors", help="Retry failed/error rows from an existing report CSV")
    p_rt.add_argument("--report", required=True, help="Previous image_scan_report.csv")
    p_rt.add_argument("--out-dir", default="scan_work/results_retried")
    p_rt.add_argument("--timeout", type=float, default=30.0)
    add_model_args(p_rt)
    p_rt.set_defaults(func=cmd_retry_errors)

    # benchmark
    p_bm = sub.add_parser("benchmark", help="Benchmark on local cleaned-images/ ground-truth set")
    p_bm.add_argument("--known-women", default="data/known_women_links.csv")
    p_bm.add_argument("--image-dir", default="cleaned-images")
    p_bm.add_argument("--neg-limit", type=int, default=120, help="Number of negative images to sample (0=all)")
    p_bm.add_argument("--out-dir", default="scan_work/benchmark")
    p_bm.add_argument("--test-korean-ocr", action="store_true", default=True)
    add_model_args(p_bm)
    p_bm.set_defaults(func=cmd_benchmark)

    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
