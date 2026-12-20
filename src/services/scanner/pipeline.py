import difflib
import logging
import threading
import re
import os
import json
from typing import Optional, Tuple, List, Dict, Any

try:
    import cv2
    import numpy as np
except ImportError:
    cv2 = None
    np = None

try:
    import torch
    from ultralytics import YOLO
except ImportError:
    torch = None
    YOLO = None

try:
    from langdetect import detect, LangDetectException
except ImportError:
    pass

try:
    import easyocr
except ImportError:
    pass

try:
    # New Engines
    from doctr.io import DocumentFile
    from doctr.models import ocr_predictor
except ImportError:
    pass  # Handled in __init__.py or via lazy loading checks

if 'src.services.scanner.models' in locals() or 'src.services.scanner.models' in globals():
    from src.services.scanner.models import OCRResult
else:
    try:
        from src.services.scanner.models import OCRResult
    except ImportError:
        pass

# Import mappings from utils
try:
    from src.core.utils import (
        REGION_TO_LANGUAGE_MAP,
        LANGUAGE_TO_LEGACY_REGION_MAP,
        normalize_card_name,
    )
except ImportError:
    # Fallback if utils not available in test context
    REGION_TO_LANGUAGE_MAP = {
        'E': 'EN', 'G': 'DE', 'F': 'FR', 'I': 'IT', 'S': 'ES', 'P': 'PT', 'J': 'JP', 'K': 'KR',
        'AE': 'EN', 'EN': 'EN', 'DE': 'DE', 'FR': 'FR', 'IT': 'IT', 'ES': 'ES', 'SP': 'ES', 'PT': 'PT', 'JP': 'JP', 'KR': 'KR'
    }
    LANGUAGE_TO_LEGACY_REGION_MAP = {
        'EN': 'E', 'DE': 'G', 'FR': 'F', 'IT': 'I', 'ES': 'S', 'PT': 'P', 'JP': 'J', 'KR': 'K'
    }
    normalize_card_name = None

try:
    from src.services.scanner.rarity_classifier import (
        MultiFrameRarityClassifier,
        CharTrigramLangFallback,
        ROI_ART,
        ROI_1ST_ED_LEGACY,
        ROI_1ST_ED_SERIES9,
        compute_art_descriptor,
        detect_edition_from_frames,
        match_alt_art_multiframe,
        parse_set_code_language,
    )
except ImportError:
    MultiFrameRarityClassifier = None
    CharTrigramLangFallback = None
    ROI_ART = (50, 110, 500, 490)
    ROI_1ST_ED_LEGACY = (20, 605, 180, 35)
    ROI_1ST_ED_SERIES9 = (205, 832, 195, 32)
    compute_art_descriptor = None
    detect_edition_from_frames = None
    match_alt_art_multiframe = None
    parse_set_code_language = None

logger = logging.getLogger(__name__)

CUSTOM_CARD_MODEL_PATH = os.path.join("data", "models", "custom_card_model.pt")


def select_compute_device(torch_module: Any = None) -> str:
    """
    Selects the best available compute device cleanly: 'cuda' -> 'mps' -> 'cpu'.
    Never raises if torch is missing, mocked, or lacks CUDA/MPS backends.
    """
    t = torch_module if torch_module is not None else globals().get("torch")
    if t is None:
        return "cpu"

    try:
        cuda = getattr(t, "cuda", None)
        if cuda is not None and callable(getattr(cuda, "is_available", None)):
            if cuda.is_available() is True:
                return "cuda"
    except Exception:
        pass

    try:
        backends = getattr(t, "backends", None)
        mps = getattr(backends, "mps", None) if backends is not None else None
        if mps is not None and callable(getattr(mps, "is_available", None)):
            if mps.is_available() is True:
                return "mps"
    except Exception:
        pass

    return "cpu"


def resolve_yolo_detect_model(
    requested_model: Optional[str] = None,
    custom_model_path: Optional[str] = None,
) -> str:
    """
    Resolves the YOLO card-detection model path, preferring a custom trained
    model at data/models/custom_card_model.pt when requested ('custom'/'auto'/None)
    and present on disk.
    """
    candidate_custom = custom_model_path or CUSTOM_CARD_MODEL_PATH
    if requested_model in (None, "", "auto", "custom"):
        if os.path.exists(candidate_custom):
            return candidate_custom
        if requested_model == "custom":
            logger.info(
                f"Custom card model not found at {candidate_custom}; falling back to yolov8l.pt"
            )
        return "yolov8l.pt"
    return requested_model

class CardScanner:
    def __init__(self):
        self.width = 600
        self.height = 875

        # ROI definitions (x, y, w, h) based on 600x875
        self.roi_set_id_search = (300, 580, 290, 80)
        # Fixed 5px art-border overlap: roi_art ends at y=600, so roi_1st_ed starts at y=605
        self.roi_1st_ed = (20, 605, 180, 35)
        # Strictly below roi_desc (y=650..830) to prevent ATK/DEF text false positives
        self.roi_1st_ed_series9 = (205, 832, 195, 32)
        self.roi_passcode = (15, 815, 190, 50)
        self.roi_desc = (35, 650, 530, 180)
        self.roi_art = (50, 110, 500, 490)
        self.roi_name = (30, 25, 480, 50)

        self.rois = {
            "set_id": self.roi_set_id_search,
            "first_ed": self.roi_1st_ed,
            "first_ed_series9": self.roi_1st_ed_series9,
            "passcode": self.roi_passcode,
            "desc": self.roi_desc,
            "art": self.roi_art,
            "name": self.roi_name
        }

        self.rarity_classifier = MultiFrameRarityClassifier() if MultiFrameRarityClassifier is not None else None
        self.lang_detector = CharTrigramLangFallback() if CharTrigramLangFallback is not None else None

        self.device = select_compute_device()

        # Lazy Init
        self.easyocr_reader = None
        self.yolo_model = None
        self.yolo_model_name = None
        self.yolo_cls_model = None
        self.yolo_cls_model_name = None
        self.doctr_model = None

        self.valid_set_codes = set()
        self.valid_card_names_norm = {} # normalized_str -> original_name

        # Translation Table for Normalization
        # Maps accented characters to their base ASCII equivalents
        self.TRANS_TABLE = str.maketrans({
            'ä': 'a', 'ö': 'o', 'ü': 'u',
            'Ä': 'A', 'Ö': 'O', 'Ü': 'U',
            'â': 'a', 'ê': 'e', 'î': 'i', 'ô': 'o', 'û': 'u',
            'Â': 'A', 'Ê': 'E', 'Î': 'I', 'Ô': 'O', 'Û': 'U',
            'à': 'a', 'è': 'e', 'ì': 'i', 'ò': 'o', 'ù': 'u',
            'À': 'A', 'È': 'E', 'Ì': 'I', 'Ò': 'O', 'Ù': 'U',
            'á': 'a', 'é': 'e', 'í': 'i', 'ó': 'o', 'ú': 'u',
            'Á': 'A', 'É': 'E', 'Í': 'I', 'Ó': 'O', 'Ú': 'U',
            'ñ': 'n', 'Ñ': 'N', 'ß': 's'
        })

        # Typo Map for ID/Passcode corrections
        self.TYPO_MAP = {
            'S': '5', 'I': '1', 'O': '0', 'Z': '7',
            'B': '8', 'G': '6', 'Q': '0', 'D': '0'
        }

    def ensure_validation_data(self):
        if not self.valid_set_codes:
            self._load_validation_data()

    def _normalize_card_name(self, text: str) -> str:
        """
        Normalizes card name text:
        1. Translates accented characters to ASCII base.
        2. Converts to lowercase.
        3. Strips non-alphanumeric characters.
        """
        if not text:
            return ""
        # Translate first, then lower, then strip
        text_trans = text.translate(self.TRANS_TABLE)
        text_lower = text_trans.lower()
        text_clean = re.sub(r'[^a-z0-9]', '', text_lower)
        return text_clean

    def _load_validation_data(self):
        try:
            db_dir = os.path.join(os.getcwd(), "data", "db")
            if not os.path.exists(db_dir):
                return

            # Helper to generate localized codes
            # Standard 2-letter regions
            supported_2_letter = ['EN', 'DE', 'FR', 'IT', 'ES', 'SP', 'PT', 'JP', 'KR', 'AE']

            files = [f for f in os.listdir(db_dir) if f.startswith("card_db") and f.endswith(".json")]

            # Temporary set to avoid duplicates during processing
            loaded_names = set()

            for fname in files:
                path = os.path.join(db_dir, fname)
                is_main_db = (fname == "card_db.json")

                try:
                    with open(path, 'r', encoding='utf-8') as f:
                        data = json.load(f)

                        for card in data:
                            # Load Card Names
                            if 'name' in card:
                                name = card['name']
                                if name not in loaded_names:
                                    loaded_names.add(name)

                                    # Use centralized normalization
                                    norm = self._normalize_card_name(name)
                                    self.valid_card_names_norm[norm] = name

                            # Load Set Codes
                            if 'card_sets' in card and card['card_sets']:
                                for s in card['card_sets']:
                                    code = s['set_code']
                                    self.valid_set_codes.add(code)

                                    # If Main DB, generate localized variants
                                    if is_main_db:
                                        self._generate_localized_codes(code, supported_2_letter)
                except Exception as e:
                    logger.error(f"Error loading {fname}: {e}")

            logger.info(f"Loaded {len(self.valid_set_codes)} set codes and {len(loaded_names)} card names.")
        except Exception as e:
            logger.error(f"Failed to load validation data: {e}")

    def _generate_localized_codes(self, en_code: str, supported_2_letter: List[str]):
        """Generates localized set codes based on English code format."""
        # Regex to parse: Prefix-RegionNumber
        m = re.match(r'^([A-Z0-9]+)-([A-Z]+)(\d+)$', en_code)
        if not m: return

        prefix, region, number = m.groups()

        # Logic:
        # If region is 2 letters (e.g. EN) -> Generate all supported 2-letter codes
        # If region is 1 letter (e.g. E) -> Generate all supported 1-letter codes via mapping

        if len(region) == 2:
            for lang in supported_2_letter:
                if lang != region:
                    self.valid_set_codes.add(f"{prefix}-{lang}{number}")

        elif len(region) == 1:
            # Find which language this legacy code belongs to (usually E=EN)
            # Use LANGUAGE_TO_LEGACY_REGION_MAP values to find other legacy codes
            for lang_code, legacy_char in LANGUAGE_TO_LEGACY_REGION_MAP.items():
                if legacy_char != region:
                    self.valid_set_codes.add(f"{prefix}-{legacy_char}{number}")

    def get_easyocr(self):
        if self.easyocr_reader is None:
            device = select_compute_device()
            self.device = device
            use_gpu = device in ("cuda", "mps")
            logger.info(f"Initializing EasyOCR Reader (device={device}, gpu={use_gpu})...")
            try:
                self.easyocr_reader = easyocr.Reader(['en'], gpu=use_gpu)
            except Exception as e:
                if use_gpu:
                    logger.warning(f"EasyOCR GPU init failed on {device} ({e}); falling back to CPU.")
                    self.easyocr_reader = easyocr.Reader(['en'], gpu=False)
                else:
                    raise
        return self.easyocr_reader

    def get_yolo(self, model_name: Optional[str] = None):
        resolved_name = resolve_yolo_detect_model(model_name)
        # If model is not loaded or loaded model is different from requested
        if self.yolo_model is None or self.yolo_model_name != resolved_name:
            logger.info(f"Initializing YOLO model ({resolved_name})...")
            try:
                self.yolo_model = YOLO(resolved_name)
                self.yolo_model_name = resolved_name
            except Exception as e:
                logger.error(f"Failed to load YOLO model {resolved_name}: {e}. Falling back to yolov8l.pt")
                if resolved_name != 'yolov8l.pt':
                    return self.get_yolo('yolov8l.pt')
                else:
                    raise
        return self.yolo_model

    def get_yolo_cls(self, model_name: str = 'yolo26l-cls.pt'):
        # If model is not loaded or loaded model is different from requested
        if self.yolo_cls_model is None or self.yolo_cls_model_name != model_name:
            logger.info(f"Initializing YOLO CLS model ({model_name})...")
            try:
                self.yolo_cls_model = YOLO(model_name)
                self.yolo_cls_model_name = model_name
            except Exception as e:
                logger.error(f"Failed to load YOLO CLS model {model_name}: {e}.")
                # Fallback to yolov8n-cls.pt if 26 is not found?
                # User specifically asked for YOLO 26.
                # If it fails, we assume it might be a download issue or typo.
                # We'll re-raise for now.
                raise
        return self.yolo_cls_model

    # One forward pass at a time on the classifier: the art-index build runs in a
    # background thread next to scans, and the feature hook is per call (#613).
    _cls_lock = threading.Lock()

    @staticmethod
    def _cls_feature_layers(model: Any) -> List[Any]:
        """The classifier head's linear layer in every copy of the network ultralytics may run.

        From the second call on, predictions run on the predictor's AutoBackend copy, not
        on ``model.model``: a hook on ``model.model`` alone fires only once (#613).
        """
        predictor = getattr(model, "predictor", None)
        roots = (getattr(getattr(predictor, "model", None), "model", None), getattr(model, "model", None))
        layers: List[Any] = []
        for root in roots:
            try:
                head = getattr(root, "model")[-1]
            except Exception:
                continue
            layer = getattr(head, "linear", None)
            if layer is None and torch is not None and isinstance(head, torch.nn.Linear):
                layer = head
            if layer is not None and all(layer is not known for known in layers):
                layers.append(layer)
        return layers

    def extract_yolo_features(self, image: Any, model_name: str = 'yolo26l-cls.pt') -> Optional[Any]:
        """
        Extracts feature embedding from the image using the classification model.
        Returns a numpy array (1D vector).
        """
        try:
            with self._cls_lock:
                model = self.get_yolo_cls(model_name)
                features = []

                def hook(module, input, output):
                    # The input of the final linear layer is the embedding
                    features.append(input[0].flatten().cpu().numpy())

                layers = self._cls_feature_layers(model)
                if not layers:
                    logger.error("Could not find linear layer in YOLO CLS head")
                    return None
                handles = [layer.register_forward_hook(hook) for layer in layers]
                try:
                    model(image, verbose=False)
                finally:
                    for handle in handles:
                        handle.remove()
                return features[0] if features else None

        except Exception as e:
            logger.error(f"Error extracting YOLO features: {e}")
            return None

    def calculate_similarity(self, embedding1: Any, embedding2: Any) -> float:
        """Calculates Cosine Similarity between two embeddings."""
        if embedding1 is None or embedding2 is None:
            return 0.0

        norm_1 = np.linalg.norm(embedding1)
        norm_2 = np.linalg.norm(embedding2)

        if norm_1 == 0 or norm_2 == 0:
            return 0.0

        return np.dot(embedding1, embedding2) / (norm_1 * norm_2)

    def get_doctr(self, *, local_only=False):
        if self.doctr_model is None:
            device = select_compute_device()
            self.device = device
            logger.info(f"Initializing DocTR (device={device})...")
            # pretrained=True downloads models if needed
            if local_only:
                # A camera retry must never initiate model downloads. Resolve
                # the installed version's checkpoint filenames from its config.
                import hashlib
                from pathlib import Path
                cache = Path(os.getenv("DOCTR_CACHE_DIR", "~/.cache/doctr")).expanduser() / "models"
                if not any(cache.glob("db_resnet50-*.pt")) or not any(cache.glob("crnn_vgg16_bn-*.pt")):
                    raise FileNotFoundError("Camera OCR not cached")
                model = ocr_predictor(det_arch='db_resnet50', reco_arch='crnn_vgg16_bn',
                                      pretrained=False, pretrained_backbone=False)
                for predictor in (model.det_predictor, model.reco_predictor):
                    name = predictor.model.cfg["url"].split("/")[-1].split("&")[0]
                    path = cache / name
                    prefix = path.stem.rsplit("-", 1)[-1]
                    with path.open("rb") as stream:
                        digest = hashlib.file_digest(stream, "sha256").hexdigest()
                    if not digest.startswith(prefix):
                        raise ValueError("Invalid cached OCR weights")
                    predictor.model.from_pretrained(str(path))
            else:
                model = ocr_predictor(det_arch='db_resnet50', reco_arch='crnn_vgg16_bn', pretrained=True)
            self.doctr_model = model
            if device == "cuda":
                try:
                    self.doctr_model = self.doctr_model.cuda()
                except Exception as e:
                    logger.warning(f"DocTR CUDA transfer failed ({e}); using CPU.")
            elif device == "mps":
                try:
                    self.doctr_model = self.doctr_model.to("mps")
                except Exception as e:
                    logger.warning(f"DocTR MPS transfer failed ({e}); using CPU.")
        return self.doctr_model

    def preprocess_image(self, frame):
        """Basic preprocessing for contour detection."""
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        blur = cv2.GaussianBlur(gray, (5, 5), 0)
        kernel = np.ones((5, 5), np.uint8)
        grad = cv2.morphologyEx(blur, cv2.MORPH_GRADIENT, kernel)
        _, thresh = cv2.threshold(grad, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        thresh = cv2.morphologyEx(thresh, cv2.MORPH_CLOSE, kernel, iterations=2)
        return thresh

    def get_fallback_crop(self, frame) -> Any:
        """Creates a 'center crop' of the frame."""
        try:
            h_frame, w_frame = frame.shape[:2]
            target_ar = self.width / self.height

            crop_h = int(h_frame * 0.7)
            crop_w = int(crop_h * target_ar)

            if crop_w > w_frame:
                crop_w = int(w_frame * 0.8)
                crop_h = int(crop_w / target_ar)

            x_start = max(0, (w_frame - crop_w) // 2)
            y_start = max(0, (h_frame - crop_h) // 2)

            crop = frame[y_start:y_start+crop_h, x_start:x_start+crop_w]

            if crop.size == 0:
                 return cv2.resize(frame, (self.width, self.height))

            resized = cv2.resize(crop, (self.width, self.height))
            return resized
        except Exception as e:
            logger.error(f"Fallback crop error: {e}")
            return cv2.resize(frame, (self.width, self.height))

    def get_roi_crop(self, warped, roi_name: str) -> Optional[Any]:
        if roi_name not in self.rois:
            return None
        x, y, w, h = self.rois[roi_name]
        return warped[y:y+h, x:x+w]

    def find_card_contour(self, frame) -> Optional[Any]:
        """Classic contour detection with relaxed edge penalty."""
        thresh = self.preprocess_image(frame)
        contours, _ = cv2.findContours(thresh, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

        if not contours:
            return None

        h_img, w_img = frame.shape[:2]
        total_area = h_img * w_img
        center_x, center_y = w_img // 2, h_img // 2

        valid_contours = []
        for cnt in contours:
            area = cv2.contourArea(cnt)
            if area > 25000 and area < total_area * 0.92:
                valid_contours.append(cnt)

        contours = valid_contours

        # Relaxed Central Bias Score
        def score_contour(cnt):
            area = cv2.contourArea(cnt)
            M = cv2.moments(cnt)
            if M["m00"] != 0:
                cX = int(M["m10"] / M["m00"])
                cY = int(M["m01"] / M["m00"])
                dist_norm = np.sqrt((cX - center_x)**2 + (cY - center_y)**2) / (np.sqrt(w_img**2 + h_img**2))
            else:
                dist_norm = 1.0

            # Reduced penalty for distance (0.5 weight instead of 1.0)
            return area * (1.0 - (dist_norm * 0.5))

        contours = sorted(contours, key=score_contour, reverse=True)

        for cnt in contours[:5]:
            hull = cv2.convexHull(cnt)
            peri = cv2.arcLength(hull, True)
            approx = cv2.approxPolyDP(hull, 0.02 * peri, True)

            rect = cv2.minAreaRect(hull)
            (center), (w, h), angle = rect

            if w == 0 or h == 0: continue
            if (w * h) > total_area * 0.92: continue

            ar = w / h
            if ar > 1: ar = 1 / ar

            # Relaxed AR check (0.55 - 0.85) to be more robust
            if 0.55 < ar < 0.85:
                box = cv2.boxPoints(rect)
                box = np.int32(box)
                return box.reshape(4, 1, 2)

        return None

    def find_card_contour_white_bg(self, frame) -> Optional[Any]:
        """
        Optimized contour detection for white backgrounds.
        Uses inverted thresholding to isolate darker cards from light background.
        """
        # 1. Convert to Gray
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)

        # 2. Gaussian Blur
        blur = cv2.GaussianBlur(gray, (5, 5), 0)

        # 3. Inverted Threshold (Background white -> Black, Card dark -> White)
        _, thresh = cv2.threshold(blur, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)

        # 4. Morphological Cleanup
        kernel = np.ones((5, 5), np.uint8)
        thresh = cv2.morphologyEx(thresh, cv2.MORPH_CLOSE, kernel, iterations=2)

        # 5. Find Contours
        contours, _ = cv2.findContours(thresh, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

        if not contours:
            return None

        h_img, w_img = frame.shape[:2]
        total_area = h_img * w_img
        candidates = []

        for cnt in contours:
            area = cv2.contourArea(cnt)

            # Ignore small noise/internal boxes (relative to frame size)
            if area < total_area * 0.02:
                continue

            # Ignore massive blobs (e.g. lighting shadows covering whole frame)
            if area > total_area * 0.95:
                continue

            hull = cv2.convexHull(cnt)
            peri = cv2.arcLength(hull, True)
            approx = cv2.approxPolyDP(hull, 0.02 * peri, True)

            if len(approx) == 4:
                rect_cnt = approx
            else:
                rect = cv2.minAreaRect(hull)
                box = cv2.boxPoints(rect)
                rect_cnt = np.int32(box)

            # Aspect Ratio Check
            rect = cv2.minAreaRect(rect_cnt)
            (center), (w, h), angle = rect

            if w == 0 or h == 0: continue
            if (w * h) > total_area * 0.92: continue

            ar = w / h
            if ar > 1: ar = 1 / ar

            # Relaxed AR filter for cards (handles stacked cards/skew)
            if 0.55 < ar < 0.95:
                # Store (Area, Contour)
                candidates.append((area, rect_cnt))

        # Sort by Area Descending (Largest valid object is likely the card, not the art box)
        candidates.sort(key=lambda x: x[0], reverse=True)

        if candidates:
            # Return the largest candidate
            return candidates[0][1].reshape(4, 1, 2)

        return None

    def find_card_yolo(self, frame, model_name='yolov8l.pt') -> Optional[Any]:
        """Finds card using YOLO object detection (Supports AABB and OBB)."""
        model = self.get_yolo(model_name)
        # Run inference
        results = model(frame, verbose=False)

        best_box = None
        max_area = 0
        h_img, w_img = frame.shape[:2]

        for result in results:
            # Check for OBB results first
            if result.obb is not None:
                for obb in result.obb:
                    # OBB format: xyxyxyxy (4 points)
                    # shape: (1, 4, 2)
                    points = obb.xyxyxyxy.cpu().numpy().reshape(4, 2)

                    # Calculate Area via Polygon
                    cnt_temp = points.astype(np.int32)
                    area = cv2.contourArea(cnt_temp)

                    if area > 25000:
                         if area > max_area:
                             max_area = area
                             # Ensure shape is (4, 1, 2)
                             best_box = cnt_temp.reshape(4, 1, 2)

            # Fallback to Axis-Aligned Boxes if no OBB found (or mixed usage)
            elif result.boxes is not None:
                boxes = result.boxes
                for box in boxes:
                    x1, y1, x2, y2 = box.xyxy[0].tolist()
                    w = x2 - x1
                    h = y2 - y1
                    area = w * h

                    ar = w / h
                    if ar > 1: ar = 1 / ar

                    # Check AR match
                    if 0.55 < ar < 0.85 and area > 25000:
                        if area > max_area:
                            max_area = area
                            # Convert AABB to contour (TL, TR, BR, BL)
                            best_box = np.array([
                                [[x1, y1]],
                                [[x2, y1]],
                                [[x2, y2]],
                                [[x1, y2]]
                            ], dtype=np.int32)

        return best_box

    def warp_card(self, frame, contour) -> Any:
        warped, _ = self._warp_card_with_angle(frame, contour)
        return warped

    def _warp_card_with_angle(self, frame, contour) -> Tuple[Any, int]:
        """Warps a 4-point contour to portrait (600x875), handling 90/270 sideways quads."""
        pts = contour.reshape(4, 2)
        rect = np.zeros((4, 2), dtype="float32")

        s = pts.sum(axis=1)
        rect[0] = pts[np.argmin(s)]
        rect[2] = pts[np.argmax(s)]

        diff = np.diff(pts, axis=1)
        rect[1] = pts[np.argmin(diff)]
        rect[3] = pts[np.argmax(diff)]

        # Detect sideways (landscape) card quad and rotate corner order 90 deg CW
        top_w = float(np.linalg.norm(rect[1] - rect[0]))
        left_h = float(np.linalg.norm(rect[3] - rect[0]))
        base_angle = 0
        if top_w > left_h * 1.1:
            # Rotate point order so long edge maps to vertical height
            rect = np.array([rect[3], rect[0], rect[1], rect[2]], dtype="float32")
            base_angle = 90

        dst = np.array([
            [0, 0],
            [self.width - 1, 0],
            [self.width - 1, self.height - 1],
            [0, self.height - 1]
        ], dtype="float32")

        M = cv2.getPerspectiveTransform(rect, dst)
        warped = cv2.warpPerspective(frame, M, (self.width, self.height))
        return warped, base_angle

    def _layout_upright_score(self, bgr_img: Any) -> float:
        """
        Scores how strongly a portrait card image matches upright Yu-Gi-Oh! layout:
        the bottom description box (y=74%..93%) is brighter and lower-saturation
        (cream text box) than the upper title+artwork band (y=7%..26%).
        """
        if np is None or bgr_img is None or not hasattr(bgr_img, "shape"):
            return 0.0
        h, w = bgr_img.shape[:2]
        if h < 16 or w < 16:
            return 0.0

        # Downscale to thumbnail for sub-millisecond evaluation when cv2 is real
        thumb = bgr_img
        if cv2 is not None and h > 220:
            try:
                resized = cv2.resize(bgr_img, (150, 219), interpolation=cv2.INTER_AREA)
                if hasattr(resized, "shape") and len(resized.shape) >= 2:
                    thumb = resized
            except Exception:
                thumb = bgr_img

        th, tw = thumb.shape[:2]
        x1, x2 = int(tw * 0.08), max(int(tw * 0.92), int(tw * 0.08) + 1)
        top_band = thumb[int(th * 0.07):max(int(th * 0.26), int(th * 0.07) + 1), x1:x2]
        bot_band = thumb[int(th * 0.74):max(int(th * 0.93), int(th * 0.74) + 1), x1:x2]

        def _band_creaminess(band: Any) -> float:
            arr = np.asarray(band, dtype=np.float32)
            if arr.size == 0:
                return 0.0
            if arr.ndim == 3 and arr.shape[2] >= 3:
                cmax = arr.max(axis=2)
                cmin = arr.min(axis=2)
                brightness = float(cmax.mean())
                saturation = float((cmax - cmin).mean())
                return brightness - 0.8 * saturation
            return float(arr.mean())

        return _band_creaminess(bot_band) - _band_creaminess(top_band)

    def orient_upright_tier0(self, warped: Any, initial_angle: int = 0) -> Tuple[Any, int]:
        """
        Lightweight Tier 0 4-way upright orientation check (0/90/180/270).
        If the image is landscape, rotates 90° CW first, then disambiguates 0° vs 180°
        using Yu-Gi-Oh! bottom description-box vs upper title/art asymmetry.
        """
        if warped is None or np is None or not hasattr(warped, "shape"):
            return warped, initial_angle % 360

        angle = initial_angle % 360
        img = warped
        h, w = img.shape[:2]

        if w > h:
            img = np.rot90(img, k=-1).copy()
            angle = (angle + 90) % 360

        upright_score = self._layout_upright_score(img)
        flipped = np.rot90(img, k=2)
        flipped_score = self._layout_upright_score(flipped)

        if flipped_score > upright_score + 2.0:
            return flipped.copy(), (angle + 180) % 360

        return img, angle

    def compute_sharpness(self, image: Any) -> Optional[float]:
        """Computes Laplacian variance sharpness score for blur gating (None if cv2 unavailable)."""
        if image is None or cv2 is None or np is None:
            return None
        try:
            gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if len(image.shape) == 3 else image
            lap = cv2.Laplacian(gray, cv2.CV_64F)
            if not hasattr(lap, "var"):
                return None
            val = lap.var()
            if isinstance(val, (int, float, np.floating, np.integer)):
                return float(val)
            return None
        except Exception:
            return None

    def _recover_stack(self, frame: Any) -> Optional[Any]:
        """Retry broken/merged outlines at a finer scale, then on a light desk.

        Only consider large central portraits. A stack can include the shadow
        and sleeves, so its outer rectangle is suitable for review only.
        """
        h, w = frame.shape[:2]
        if w <= h or h < 360 or np.ptp(frame[::8, ::8]) < 24:
            return None

        def plausible(box):
            if box is None:
                return False
            (cx, cy), sides, _ = cv2.minAreaRect(box)
            short, long = sorted(sides)
            return (abs(cx - w / 2) <= w * .2 and abs(cy - h / 2) <= h * .15
                    and .70 * h <= long <= 1.10 * h and .55 * long <= short <= .95 * long)

        if h < 1440:
            # Reduce the effective size of classic's fixed morphological kernel.
            scale = min(1.5, 1440 / h, 2560 / w)
            if scale > 1:
                large = cv2.resize(frame, None, fx=scale, fy=scale)
                box = self.find_card_contour(large)
                if box is not None:
                    box = np.rint(box / scale).astype(np.int32)
                    if plausible(box):
                        return box
        box = self.find_card_contour_white_bg(frame)
        return box if plausible(box) else None

    def detect_and_orient_card(
        self,
        frame: Any,
        prep_method: str = "classic",
        allow_fallback_crop: bool = False,
    ) -> Tuple[Optional[Any], Dict[str, Any]]:
        """
        Tier 0 Fast Gate & Orientation:
        Detects a card quad, rejects frames with no valid card contour (eliminating
        silent center-crop leaks unless allow_fallback_crop=True), warps to portrait,
        and runs 4-way upright orientation check.
        """
        contour = None
        if prep_method == "custom":
            contour = self.find_card_yolo(frame, model_name="custom")
        elif prep_method == "yolo":
            contour = self.find_card_yolo(frame, model_name='yolov8n-obb.pt')
        elif prep_method == "yolo26":
            contour = self.find_card_yolo(frame, model_name='yolo26l-obb.pt')
        elif prep_method == "classic_white_bg":
            contour = self.find_card_contour_white_bg(frame)
        else:
            contour = self.find_card_contour(frame)

        recovered = False
        if contour is None and prep_method == "classic" and not allow_fallback_crop:
            contour = self._recover_stack(frame)
            recovered = contour is not None

        if contour is None:
            if not allow_fallback_crop:
                return None, {
                    "no_card_detected": True,
                    "reason": f"{prep_method}_no_card_contour",
                    "orientation_angle": 0,
                    "sharpness": None,
                }
            warped = self.get_fallback_crop(frame)
            warped, angle = self.orient_upright_tier0(warped, initial_angle=0)
            return warped, {
                "no_card_detected": False,
                "reason": "fallback_crop",
                "orientation_angle": angle,
                "sharpness": self.compute_sharpness(warped),
            }

        warped, base_angle = self._warp_card_with_angle(frame, contour)
        warped, final_angle = self.orient_upright_tier0(warped, initial_angle=base_angle)
        sharpness = self.compute_sharpness(warped)
        return warped, {
            "no_card_detected": False,
            "reason": "stack_outline" if recovered else None,
            "orientation_angle": final_angle,
            "sharpness": sharpness,
        }

    def apply_clahe(self, image: Any) -> Any:
        """Applies LAB L-channel CLAHE contrast enhancement for Tier 2 glare/dim recovery."""
        if image is None or cv2 is None:
            return image
        try:
            clahe = cv2.createCLAHE(clipLimit=2.5, tileGridSize=(8, 8))
            if hasattr(image, "ndim") and image.ndim == 3 and image.shape[2] == 3:
                lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
                l_ch, a_ch, b_ch = cv2.split(lab)
                l_eq = clahe.apply(l_ch)
                merged = cv2.merge((l_eq, a_ch, b_ch))
                return cv2.cvtColor(merged, cv2.COLOR_LAB2BGR)
            return clahe.apply(image)
        except Exception as e:
            logger.debug(f"CLAHE enhancement skipped: {e}")
            return image

    def _run_ocr_on_crop(self, crop: Any, engine: str = 'easyocr') -> Tuple[List[str], List[float], Any]:
        """Runs OCR on a single small ROI crop with modest height normalization."""
        raw_text_list: List[str] = []
        confidences: List[float] = []
        raw_result: Any = None

        if crop is None or not hasattr(crop, "shape") or crop.size == 0:
            return raw_text_list, confidences, raw_result

        h, w = crop.shape[:2]
        roi_img = crop
        # Modest upscale only for tiny ROI strips (avoid 1600px full-frame bloat)
        if cv2 is not None and 0 < h < 64:
            scale = 64.0 / float(h)
            roi_img = cv2.resize(crop, (0, 0), fx=scale, fy=scale)

        if engine == 'doctr':
            model = self.get_doctr()
            rgb_img = cv2.cvtColor(roi_img, cv2.COLOR_BGR2RGB)
            raw_result = model([rgb_img])
            for page in raw_result.pages:
                for block in page.blocks:
                    for line in block.lines:
                        for word in line.words:
                            raw_text_list.append(word.value)
                            confidences.append(word.confidence)
        elif engine == 'easyocr':
            reader = self.get_easyocr()
            results = reader.readtext(roi_img, detail=1, paragraph=False, mag_ratio=1.2)
            raw_result = results
            for (_bbox, text, conf) in results:
                raw_text_list.append(text)
                confidences.append(conf)
        else:
            logger.warning(f"Unknown OCR engine: {engine}")

        return raw_text_list, confidences, raw_result

    FUZZY_NAME_CUTOFF = 0.88

    def _match_card_name_texts(self, texts: List[str]) -> Optional[str]:
        """Matches extracted name-ROI text lines against normalized DB card names."""
        return self._match_card_name_detail(texts)[0]

    def _match_card_name_detail(self, texts: List[str]) -> Tuple[Optional[str], bool, List[str]]:
        """``(name, fuzzy, alternatives)`` for the name-ROI text lines.

        An exact normalized match wins. Otherwise a fuzzy fallback catches one or two
        misread letters ("loyous" for "Joyous"): only long names and a strict ratio, so
        short noise never turns into a card name. A fuzzy match is reported as such, with
        every other real name within the same threshold as ``alternatives`` (e.g.
        "Cosmo Neos" / "Chaos Neos"), so callers can score it lower and flag it ambiguous.
        """
        self.ensure_validation_data()
        if not texts:
            return None, False, []
        candidates = [" ".join(texts).strip()] + [t.strip() for t in texts if t and t.strip()]
        for cand in candidates:
            if len(cand) < 3:
                continue
            norm = self._normalize_card_name(cand)
            if norm in self.valid_card_names_norm:
                return self.valid_card_names_norm[norm], False, []
        for cand in candidates:
            norm = self._normalize_card_name(cand)
            if len(norm) < 8:
                continue
            close = difflib.get_close_matches(norm, self.valid_card_names_norm.keys(), n=4,
                                              cutoff=self.FUZZY_NAME_CUTOFF)
            if close:
                names = [self.valid_card_names_norm[c] for c in close]
                others = [n for n in dict.fromkeys(names[1:]) if n != names[0]]
                return names[0], True, others
        return None, False, []

    def ocr_scan_rois(
        self,
        warped: Any,
        engine: str = 'easyocr',
        enhance_clahe: bool = False,
        shift_px: int = 0,
    ) -> 'OCRResult':
        """
        Tier 1/2 Targeted ROI OCR: scans only the structured card ROIs
        (roi_set_id, roi_passcode, roi_name, roi_1st_ed) in a single pass.
        """
        img = self.apply_clahe(warped) if enhance_clahe else warped
        h_img, w_img = img.shape[:2] if hasattr(img, "shape") else (self.height, self.width)

        def _crop_roi(roi_tuple: Tuple[int, int, int, int]) -> Any:
            x, y, rw, rh = roi_tuple
            y0 = max(0, min(h_img - 1, y + shift_px))
            y1 = max(y0 + 1, min(h_img, y + rh + shift_px))
            x0 = max(0, min(w_img - 1, x))
            x1 = max(x0 + 1, min(w_img, x + rw))
            return img[y0:y1, x0:x1]

        all_texts: List[str] = []
        set_texts, set_confs, _ = self._run_ocr_on_crop(_crop_roi(self.roi_set_id_search), engine=engine)
        pass_texts, _, _ = self._run_ocr_on_crop(_crop_roi(self.roi_passcode), engine=engine)
        name_texts, _, name_raw = self._run_ocr_on_crop(_crop_roi(self.roi_name), engine=engine)
        ed_texts, _, _ = self._run_ocr_on_crop(_crop_roi(self.roi_1st_ed), engine=engine)
        if not ed_texts:
            ed_s9_texts, _, _ = self._run_ocr_on_crop(_crop_roi(self.roi_1st_ed_series9), engine=engine)
            ed_texts.extend(ed_s9_texts)

        all_texts.extend(set_texts)
        all_texts.extend(name_texts)
        all_texts.extend(ed_texts)
        all_texts.extend(pass_texts)
        full_text = " | ".join(all_texts)

        roi_1st_ed_text = " ".join(ed_texts).strip() or None
        set_id, set_id_conf, lang = self._parse_set_id(set_texts, set_confs, " | ".join(set_texts))
        card_passcode = self._parse_passcode(pass_texts or all_texts)

        # If set_id is missing or neutral (e.g. LOB-001), scan roi_desc for language fallback
        roi_desc_text: Optional[str] = None
        set_lang = parse_set_code_language(set_id) if parse_set_code_language is not None else None
        if set_lang is None:
            desc_texts, _, _ = self._run_ocr_on_crop(_crop_roi(self.roi_desc), engine=engine)
            roi_desc_text = " ".join(desc_texts).strip() or None
        if self.lang_detector is not None:
            lang, _, _ = self.lang_detector.detect(
                set_id,
                roi_1st_ed_text=roi_1st_ed_text or "",
                desc_text=roi_desc_text or "",
            )

        card_name = None
        name_fuzzy, name_alternatives = False, []
        if engine == 'doctr' and name_raw is not None:
            card_name = self._parse_card_name(name_raw, engine='doctr', scope='roi')
        if not card_name:
            card_name, name_fuzzy, name_alternatives = self._match_card_name_detail(name_texts)

        atk, def_val = self._extract_stats(full_text)
        card_type = self._detect_card_type(full_text)
        scope_label = "roi_clahe" if enhance_clahe else "roi"

        return OCRResult(
            engine=engine,
            scope=scope_label,
            raw_text=full_text,
            set_id=set_id,
            card_passcode=card_passcode,
            card_name=card_name,
            set_id_conf=set_id_conf * 100.0,
            language=lang,
            atk=atk,
            def_val=def_val,
            card_type=card_type,
            roi_1st_ed_text=roi_1st_ed_text,
            roi_desc_text=roi_desc_text,
            card_name_fuzzy=name_fuzzy,
            card_name_alternatives=name_alternatives,
        )

    def read_print_strip(self, warped: Any, pendulum: bool = False, engine: str = "easyocr") -> Optional[str]:
        """Read a small, magnified alternate window without guessing characters."""
        if pendulum:
            strip = warped[778:843, 12:250]
        else:
            # The artwork edge moves when a sleeve or lower card enters the warp.
            strip = warped[540:697, 314:593]
        enlarged = cv2.resize(strip, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
        if engine == "easyocr":
            hits = self.get_easyocr().readtext(
                enlarged, detail=1, paragraph=False, allowlist="ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-"
            )
            pairs = [(text, conf) for _, text, conf in hits]
        else:
            texts, confidences, _ = self._run_ocr_on_crop(enlarged, engine=engine)
            pairs = list(zip(texts, confidences))
        codes = {text for text, conf in pairs
                 if conf >= .35 and re.fullmatch(r"[A-Z0-9]{3,4}-[A-Z]{0,3}[0-9]{2,3}", text)}
        return next(iter(codes)) if len(codes) == 1 else None

    def ocr_scan_tier2(
        self,
        warped: Any,
        primary_engine: str = 'easyocr',
        secondary_engine: Optional[str] = 'doctr',
    ) -> List['OCRResult']:
        """
        Tier 2 High-Accuracy Verification:
        Runs CLAHE-enhanced ROI OCR + shifted multi-crop verification and an
        optional secondary OCR engine when Tier 1 confidence is below threshold.
        """
        results: List[OCRResult] = []
        try:
            results.append(self.ocr_scan_rois(warped, engine=primary_engine, enhance_clahe=True, shift_px=0))
        except Exception as e:
            logger.error(f"Tier 2 CLAHE ROI OCR ({primary_engine}) failed: {e}")

        try:
            results.append(self.ocr_scan_rois(warped, engine=primary_engine, enhance_clahe=True, shift_px=6))
        except Exception as e:
            logger.error(f"Tier 2 shifted multi-crop OCR ({primary_engine}) failed: {e}")

        if secondary_engine and secondary_engine != primary_engine:
            try:
                results.append(self.ocr_scan_rois(warped, engine=secondary_engine, enhance_clahe=True, shift_px=0))
            except Exception as e:
                logger.warning(f"Tier 2 secondary OCR ({secondary_engine}) unavailable/failed: {e}")

        return results

    def ocr_scan(self, image: Any, engine: str = 'easyocr', scope: str = 'full') -> 'OCRResult':
        """
        Runs OCR on the provided image using the specified engine.
        Returns an OCRResult Pydantic model.
        """
        raw_text_list = []
        confidences = []
        full_text = ""
        set_id = None
        set_id_conf = 0.0
        lang = "EN"
        card_name = None
        card_passcode = None

        try:
            # Resize for better small text detection (standard strategy)
            h, w = image.shape[:2]
            if w < 1000:
                 scale = 1600 / w
                 image = cv2.resize(image, (0, 0), fx=scale, fy=scale)

            if engine == 'doctr':
                model = self.get_doctr()
                # DocTR expects RGB
                rgb_img = cv2.cvtColor(image, cv2.COLOR_BGR2RGB)
                # Pass list of numpy arrays directly to the model
                result = model([rgb_img])
                # Iterate result: Document -> Page -> Block -> Line -> Word
                for page in result.pages:
                    for block in page.blocks:
                        for line in block.lines:
                            for word in line.words:
                                raw_text_list.append(word.value)
                                confidences.append(word.confidence)

                # Card Name Extraction (DocTR + Crop or Full)
                card_name = self._parse_card_name(result, engine, scope=scope)

            elif engine == 'easyocr':
                reader = self.get_easyocr()
                results = reader.readtext(image, detail=1, paragraph=False, mag_ratio=1.5)
                for (bbox, text, conf) in results:
                    raw_text_list.append(text)
                    confidences.append(conf)

            else:
                logger.warning(f"Unknown OCR engine: {engine}")

            full_text = " | ".join(raw_text_list)

            # Parse Set ID (pass full_text for global regex fallback)
            set_id, set_id_conf, lang = self._parse_set_id(raw_text_list, confidences, full_text)

            # Parse Passcode
            card_passcode = self._parse_passcode(raw_text_list)

        except Exception as e:
            logger.error(f"OCR Scan Error ({engine}): {e}")
            full_text = " | ".join(raw_text_list)

        # Extract Stats & Type
        atk, def_val = self._extract_stats(full_text)
        card_type = self._detect_card_type(full_text)

        return OCRResult(
            engine=engine,
            scope=scope,
            raw_text=full_text,
            set_id=set_id,
            card_passcode=card_passcode,
            card_name=card_name,
            set_id_conf=set_id_conf * 100, # Normalize to 0-100
            language=lang,
            atk=atk,
            def_val=def_val,
            card_type=card_type
        )

    def _extract_stats(self, text: str) -> Tuple[Optional[str], Optional[str]]:
        """Extracts ATK and DEF values from text."""
        # Simple regex for ATK/DEF
        # Supports ATK/1800, ATK / 1800, ATK: 1800 etc.
        # And ? for values.
        atk_match = re.search(r'ATK\s*[:/.]?\s*([0-9?]+)', text, re.IGNORECASE)
        def_match = re.search(r'DEF\s*[:/.]?\s*([0-9?]+)', text, re.IGNORECASE)

        atk = atk_match.group(1) if atk_match else None
        def_val = def_match.group(1) if def_match else None
        return atk, def_val

    def _detect_card_type(self, text: str) -> Optional[str]:
        """Detects Spell/Trap keywords early in the text."""
        # Restrict to first 100 characters to ensure we are looking at the top of the card
        # (Relative beginning of OCR text)
        limit = 100
        upper_text = text[:limit].upper()

        # Prioritize finding these keywords
        if "SPELL CARD" in upper_text or "SPELL | CARD" in upper_text or "CARTE MAGIE" in upper_text or "ZAUBERKARTE" in upper_text:
            return "Spell"
        if "TRAP CARD" in upper_text or "TRAP | CARD" in upper_text or "CARTE PIÈGE" in upper_text or "FALLENKARTE" in upper_text:
            return "Trap"
        return None

    def _parse_card_name(self, raw_result: Any, engine: str, scope: str = 'full') -> Optional[str]:
        """Extracts card name from OCR result using Robust Database Matching."""
        self.ensure_validation_data()
        if engine != 'doctr':
             return None

        try:
            # Helper to check a string candidate
            def check_candidate(candidate_str):
                if not candidate_str or len(candidate_str) < 3: return None

                # Normalize OCR output using the same logic as DB loading
                # This ensures characters like 'Â' are mapped to 'A' instead of stripped
                norm = self._normalize_card_name(candidate_str)

                if norm in self.valid_card_names_norm:
                    return self.valid_card_names_norm[norm]

                return None

            # Iterate blocks/lines
            for page in raw_result.pages:
                for block in page.blocks:
                    # 1. Check Full Block
                    block_text_lines = []
                    for line in block.lines:
                        line_text = " ".join([w.value for w in line.words])
                        block_text_lines.append(line_text)

                    full_block = " ".join(block_text_lines).strip()
                    match = check_candidate(full_block)
                    if match: return match

                    # 2. Check Individual Lines (Fallback)
                    for line_txt in block_text_lines:
                        match = check_candidate(line_txt.strip())
                        if match: return match

        except Exception as e:
            logger.error(f"Error parsing card name (DocTR): {e}")

        return None

    def _parse_passcode(self, texts: List[str]) -> Optional[str]:
        """Extracts 8-digit passcode from text, handling typos."""

        def normalize_number(txt):
            res = ""
            for char in txt:
                res += self.TYPO_MAP.get(char, char)
            return res

        candidates = []
        # Regex for 8 digits. We use word boundary to avoid partial matches of longer numbers if any.
        pattern = re.compile(r'\b\d{8}\b')

        for text in texts:
             # Normalize first
             text_norm = normalize_number(text.upper())

             # Standard regex
             matches = pattern.findall(text_norm)
             candidates.extend(matches)

             # Also try removing spaces for the whole line (e.g. 1234 5678)
             text_nospace = text_norm.replace(" ", "")
             matches_ns = pattern.findall(text_nospace)
             candidates.extend(matches_ns)

        if candidates:
            # Return the last one found (likely bottom of text)
            return candidates[-1]

        return None

    def _parse_set_id(self, texts: List[str], confs: List[float], full_text: str = "") -> Tuple[Optional[str], float, str]:
        """Extracts Set ID and Language from text lines."""
        self.ensure_validation_data()
        # Groups: 1=Prefix, 2=Region(Optional), 3=Number
        # Allow letters in Number group for typo detection (S, O, Z, etc.)
        pattern = re.compile(r'([A-Z0-9]{3,4})[- ]?([A-Z0-9]{0,2})?[-]?([A-Z0-9]{3})')

        candidates = []

        def normalize_number_part(txt):
            res = ""
            for char in txt:
                res += self.TYPO_MAP.get(char, char)
            return res

        def validate_and_score(raw_code, region_part, base_conf, list_index):
            is_valid = raw_code in self.valid_set_codes

            score = base_conf

            # 1. DB Validity Boost (Highest Importance)
            if is_valid:
                score += 0.5

            # 2. Region Format Validation & Boost
            # Standard 2-letter or Legacy 1-letter
            if region_part in REGION_TO_LANGUAGE_MAP or region_part in LANGUAGE_TO_LEGACY_REGION_MAP.values():
                score += 0.2
            elif len(region_part) > 0:
                 # Penalty for unknown region codes (e.g. random letters)
                 score -= 0.1

            # 3. Penalize All-Number Prefixes (e.g. 8552-0851)
            parts = raw_code.split('-')
            if parts and parts[0].isdigit():
                score -= 0.5

            # 4. Position Weighting (Prefer earlier candidates)
            # Assumption: Set ID is usually in the first few lines or bottom (if not cropped properly).
            # But prompt says "more in the beginning of the output text".
            # Penalty increases with index.
            if list_index < 5:
                score += 0.1
            else:
                score -= (list_index * 0.01)

            # Catalog membership and position rank candidates, but they
            # cannot make a weak OCR observation more certain.
            return raw_code, score, min(1.0, max(0.0, base_conf))

        # A. Line-by-line Search
        for i, text in enumerate(texts):
            # Try both raw (stripped) and space-merged versions
            text_stripped = text.strip().upper()
            text_merged = text_stripped.replace(" ", "")

            # Use a set to avoid duplicates per line
            line_candidates = set()

            for t_in in [text_stripped, text_merged]:
                matches = pattern.finditer(t_in)
                for m in matches:
                    prefix = m.group(1)
                    region = m.group(2) if m.group(2) else ""
                    number_raw = m.group(3)

                    # 1. Direct Match
                    code_direct = f"{prefix}-{region}{number_raw}" if region else f"{prefix}-{number_raw}"
                    line_candidates.add((code_direct, region, number_raw))

                    # 2. Typo Fixes
                    number_fixed = normalize_number_part(number_raw)
                    region_fixed = region.replace('0', 'O')

                    code_fixed = f"{prefix}-{region_fixed}{number_fixed}" if region_fixed else f"{prefix}-{number_fixed}"
                    line_candidates.add((code_fixed, region_fixed, number_fixed))

            # Process candidates for this line
            base_conf = confs[i] if i < len(confs) else 0.5

            for code, region, num_part in line_candidates:
                # Basic sanity check: Number part must be digits OR the code must be valid in DB
                # This allows codes like SHSP-ENSE1 to pass through if they exist in the DB
                if num_part.isdigit() or code in self.valid_set_codes:
                    v_code, v_score, confidence = validate_and_score(code, region, base_conf, i)
                    candidates.append((v_code, v_score, region, confidence))

        # B. Fallback: Full Text Regex
        if not candidates and full_text:
             clean_full = full_text.upper().replace(" ", "")
             matches = pattern.finditer(clean_full)
             for m in matches:
                prefix = m.group(1)
                region = m.group(2) if m.group(2) else ""
                number_raw = m.group(3)

                # 1. Try Direct (Raw) Match
                # Allows SHSP-ENSE1 if it is valid
                code_direct = f"{prefix}-{region}{number_raw}" if region else f"{prefix}-{number_raw}"
                if code_direct in self.valid_set_codes:
                    v_code, v_score, confidence = validate_and_score(code_direct, region, 0.4, 5)
                    candidates.append((v_code, v_score, region, confidence))

                # 2. Try Typo Fixes
                number_fixed = normalize_number_part(number_raw)
                region_fixed = region.replace('0', 'O')
                code_fixed = f"{prefix}-{region_fixed}{number_fixed}" if region_fixed else f"{prefix}-{number_fixed}"

                if number_fixed.isdigit() or code_fixed in self.valid_set_codes:
                    # Use a moderate index for fallback (e.g., 5) to avoid huge penalties but not boost as "early"
                    v_code, v_score, confidence = validate_and_score(code_fixed, region_fixed, 0.4, 5)
                    candidates.append((v_code, v_score, region_fixed, confidence))

        if not candidates:
            return None, 0.0, "EN"

        candidates.sort(key=lambda x: x[1], reverse=True)
        best_id, _, best_region, best_confidence = candidates[0]

        lang = "EN"
        if best_region in REGION_TO_LANGUAGE_MAP:
            lang = REGION_TO_LANGUAGE_MAP[best_region]

        return best_id, best_confidence, lang

    def detect_edition_detailed(
        self,
        frames: List[Any],
        roi_1st_ed_text: str = "",
    ) -> Dict[str, Any]:
        """
        Inspects ONLY the dedicated edition ROIs (pre-Series 9 trimmed below
        the art border + Series 9+ bottom-left) for 1st Edition / Limited
        Edition / Unlimited. Never scans card description text.
        """
        if detect_edition_from_frames is None or not frames:
            return {
                "edition": "Unlimited",
                "first_edition": False,
                "confidence": 0.0,
                "accepted": True,
                "ink_ratio": 0.0,
            }
        ink_thr = (
            self.rarity_classifier.ink_threshold
            if self.rarity_classifier is not None
            else 0.025
        )
        return detect_edition_from_frames(
            frames,
            roi_1st_ed_text=roi_1st_ed_text or "",
            ink_threshold=ink_thr,
        )

    def detect_first_edition(
        self,
        text_sources: List[str],
        frames: Optional[List[Any]] = None,
        roi_1st_ed_text: Optional[str] = None,
    ) -> bool:
        """
        Dedicated 1st Edition check.
        When ``frames`` is supplied, inspects ONLY ``roi_1st_ed`` (pre-Series 9
        and Series 9+) pixels + ``roi_1st_ed_text`` so card description text
        containing "Special Edition" / "Limited Edition" never causes a false
        positive.
        When called in legacy text-only mode, matches strict 1st-edition phrases
        rather than bare "EDITION".
        """
        if frames:
            ed_res = self.detect_edition_detailed(frames, roi_1st_ed_text=roi_1st_ed_text or "")
            return bool(ed_res.get("first_edition", False))

        if roi_1st_ed_text is not None:
            upper = roi_1st_ed_text.upper()
            if any(tok in upper for tok in ("LIMITED", "LIMITIERTE", "LIMITEE", "LIMITÉE", "LIMITATA", "LIMITADA")):
                return False
            return any(
                tok in upper
                for tok in ("1ST", "1.", "1RE", "1ÈRE", "1A", "AUFLAGE", "EDITION", "EDIZIONE", "EDICION", "EDICIÓN", "EDICAO", "EDIÇÃO")
            )

        # Legacy text-only fallback: strict 1st-edition phrases only (rejects "Special Edition" / "Limited Edition")
        strict_phrases = (
            "1ST EDITION", "FIRST EDITION", "1. AUFLAGE", "1RE EDITION", "1RE ÉDITION",
            "1ERE EDITION", "1ÈRE ÉDITION", "1A EDIZIONE", "1A EDICION", "1A EDICIÓN",
            "1A EDICAO", "1A EDIÇÃO",
        )
        for text in text_sources or []:
            if not text:
                continue
            upper_text = re.sub(r"\s+", " ", text.upper())
            if any(phrase in upper_text for phrase in strict_phrases):
                return True
        return False

    def detect_language_detailed(
        self,
        warped: Any,
        set_id: Optional[str],
        roi_1st_ed_text: str = "",
        desc_text: str = "",
    ) -> Tuple[str, float, str]:
        """
        Combines longest-match set-code region parsing (2-letter + legacy 1-letter + AE)
        with lightweight ``CharTrigramLangFallback`` when set_id is occluded or neutral
        (e.g. ``LOB-001``). Routes low-confidence / heavy-glare text to review
        (source="fallback_uncertain") rather than silently guessing.
        """
        if self.lang_detector is None:
            return "EN", 0.5, "fallback_uncertain"

        if parse_set_code_language is not None:
            from_code = parse_set_code_language(set_id)
            if from_code is not None:
                return from_code, 0.995, "set_code"

        effective_desc = desc_text or ""
        if not effective_desc and warped is not None and hasattr(warped, "shape"):
            try:
                x, y, w, h = self.roi_desc
                roi = warped[y:y + h, x:x + w]
                desc_texts, _, _ = self._run_ocr_on_crop(roi, engine="easyocr")
                effective_desc = " ".join(desc_texts).strip()
            except Exception:
                pass

        return self.lang_detector.detect(
            set_id,
            roi_1st_ed_text=roi_1st_ed_text or "",
            desc_text=effective_desc,
        )

    def detect_language(
        self,
        warped: Any,
        set_id: Optional[str],
        roi_1st_ed_text: str = "",
        desc_text: str = "",
    ) -> str:
        """Determines card language using set-code parser + CharTrigramLangFallback."""
        lang, _, _ = self.detect_language_detailed(
            warped,
            set_id,
            roi_1st_ed_text=roi_1st_ed_text,
            desc_text=desc_text,
        )
        return lang

    def match_alt_art_constrained(
        self,
        frames: List[Any],
        ref_paths_by_id: Dict[int, str],
        tau_margin: float = 0.04,
        min_cosine: float = 0.75,
    ) -> Dict[str, Any]:
        """
        Constrains alt-art (``image_id``) comparison strictly to the matched card's
        ``card_images`` reference files using temporal-median Lab + HOG-lite cosine
        similarity. Routes close ties to Review Queue instead of guessing.
        """
        if not frames or not ref_paths_by_id or compute_art_descriptor is None or match_alt_art_multiframe is None:
            return {
                "best_image_id": None,
                "alt_art_confidence": 0.0,
                "margin": 0.0,
                "accepted": False,
                "alt_art_candidates": [],
            }

        ref_descriptors: Dict[int, Any] = {}
        x, y, w, h = self.roi_art
        for img_id, ref_path in ref_paths_by_id.items():
            if not ref_path or cv2 is None:
                continue
            try:
                ref_img = cv2.imread(ref_path)
                if ref_img is None:
                    continue
                h_ref, w_ref = ref_img.shape[:2]
                if w_ref > 0 and 1.35 < (h_ref / float(w_ref)) < 1.65:
                    ref_resized = cv2.resize(ref_img, (self.width, self.height))
                    ref_art = ref_resized[y:y + h, x:x + w]
                else:
                    ref_art = ref_img
                ref_descriptors[int(img_id)] = compute_art_descriptor(ref_art)
            except Exception as e:
                logger.debug(f"Could not compute alt-art descriptor for {ref_path}: {e}")

        if not ref_descriptors:
            return {
                "best_image_id": None,
                "alt_art_confidence": 0.0,
                "margin": 0.0,
                "accepted": False,
                "alt_art_candidates": [],
            }

        return match_alt_art_multiframe(
            frames,
            ref_descriptors,
            tau_margin=tau_margin,
            min_cosine=min_cosine,
        )

    def match_artwork(self, warped, reference_paths: List[str]) -> Tuple[Optional[str], int]:
        """Matches artwork using ORB features."""
        if not reference_paths:
            return None, 0

        orb = cv2.ORB_create()
        bf = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True)

        x, y, w, h = self.roi_art
        scan_art = warped[y:y+h, x:x+w]
        scan_kp, scan_des = orb.detectAndCompute(scan_art, None)

        if scan_des is None:
            return None, 0

        best_match_count = 0
        best_image_path = None

        runner_up = 0
        for ref_path in dict.fromkeys(reference_paths):
            try:
                ref_img = cv2.imread(ref_path)
                if ref_img is None: continue

                h_ref, w_ref = ref_img.shape[:2]
                if 1.4 < h_ref / w_ref < 1.6:
                    ref_resized = cv2.resize(ref_img, (self.width, self.height))
                    ref_art = ref_resized[y:y+h, x:x+w]
                    kp, des = orb.detectAndCompute(ref_art, None)
                else:
                    kp, des = orb.detectAndCompute(ref_img, None)

                if des is None: continue

                matches = bf.match(scan_des, des)
                good_matches = [m for m in matches if m.distance < 60]
                # Similar-looking textures produce many accidental descriptor
                # matches. Require one coherent transform across the artwork.
                if len(good_matches) < 11:
                    continue
                src = np.float32([scan_kp[m.queryIdx].pt for m in good_matches])
                dst = np.float32([kp[m.trainIdx].pt for m in good_matches])
                transform, mask = cv2.estimateAffinePartial2D(
                    src, dst, method=cv2.RANSAC, ransacReprojThreshold=4.0
                )
                if transform is None or mask is None:
                    continue
                inliers = src[mask.ravel() != 0]
                count = len(inliers)
                if count < max(11, 0.35 * len(good_matches)):
                    continue
                if cv2.contourArea(cv2.convexHull(inliers)) < 0.05 * w * h:
                    continue
                runner_up = max(runner_up, min(count, best_match_count))

                if count > best_match_count:
                    best_match_count = count
                    best_image_path = ref_path

            except Exception as e:
                logger.error(f"Error matching artwork for {ref_path}: {e}")

        if best_match_count > 10 and best_match_count >= 1.3 * runner_up:
            return best_image_path, best_match_count

        return None, 0

    def analyze_rarity(
        self,
        frames: List[Any],
        db_plausible_rarities: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """
        Runs the multi-frame temporal specular + directional FFT + name-band
        metallic + border holo rarity classifier (with graceful 1-frame fallback).
        """
        if self.rarity_classifier is None or not frames:
            return {
                "visual_tier": "Common",
                "pred_rarity": None,
                "top_candidate": "Common",
                "rarity_confidence": 0.0,
                "rarity_margin": 0.0,
                "rarity_auto_accept": False,
                "ambiguity": True,
                "review_reason": "ambiguous_rarity",
                "rarity_candidates": list(db_plausible_rarities or []),
                "ranked_candidates": [],
                "tier_probs": {},
                "frame_count": len(frames) if frames else 0,
            }
        return self.rarity_classifier.classify_frames(
            frames,
            db_plausible_rarities=db_plausible_rarities,
        )

    def detect_rarity_visual(self, warped, frames: Optional[List[Any]] = None) -> str:
        """
        Visual rarity summary string backed by the multi-frame rarity classifier
        (maintains backward-compatible ``"<Tier> (<pct>%)"`` format).
        """
        frame_list = list(frames) if frames else ([warped] if warped is not None else [])
        if self.rarity_classifier is not None and frame_list:
            res = self.rarity_classifier.classify_frames(frame_list)
            tier = res.get("visual_tier", "Common")
            conf = float(res.get("rarity_confidence", 0.0))
            return f"{tier} ({int(round(conf * 100))}%)"
        return "Common (50%)"

    def debug_draw_rois(self, image=None):
        """Draws ROIs on the provided image."""
        if image is not None:
             canvas = image.copy()
        else:
             canvas = np.zeros((self.height, self.width, 3), dtype=np.uint8)

        def draw_roi(roi, color):
            x, y, w, h = roi
            cv2.rectangle(canvas, (x, y), (x + w, y + h), color, 2)

        cv2.rectangle(canvas, (0, 0), (self.width, self.height), (0, 255, 0), 4)
        draw_roi(self.roi_set_id_search, (0, 0, 255))
        draw_roi(self.roi_1st_ed, (255, 0, 0))
        draw_roi(self.roi_name, (0, 255, 255))
        draw_roi(self.roi_art, (255, 255, 255)) # Changed color for visibility

        return canvas
