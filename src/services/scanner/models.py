from pydantic import BaseModel, Field
from typing import List, Optional, Dict, Any, Union

class OCRResult(BaseModel):
    engine: str
    scope: str = "full" # full or crop
    raw_text: str
    set_id: Optional[str] = None
    card_passcode: Optional[str] = None
    card_name: Optional[str] = None
    set_id_conf: float = 0.0
    language: str = "EN"
    atk: Optional[str] = None
    def_val: Optional[str] = Field(None, alias="def")
    card_type: Optional[str] = None # "Spell", "Trap", "Monster" (inferred)
    roi_1st_ed_text: Optional[str] = None
    roi_desc_text: Optional[str] = None
    # The name was matched approximately (OCR slip), not exactly; other real card names
    # within the same fuzzy threshold are listed, so the match is flagged ambiguous (#575).
    conflicting_reads: bool = False
    card_name_fuzzy: bool = False
    card_name_alternatives: List[str] = Field(default_factory=list)

class ScanStep(BaseModel):
    name: str
    status: str # SUCCESS, FAIL
    details: Optional[str] = None

class ScanRequest(BaseModel):
    id: str
    timestamp: float
    filepath: Optional[str] = None
    options: Dict[str, Any]
    type: str = "Manual Scan"
    filename: str
    image_bytes: Optional[bytes] = Field(default=None, exclude=True)
    frames_bytes: Optional[List[bytes]] = Field(default=None, exclude=True)

class CandidatePrinting(BaseModel):
    """Structured candidate printing for matching and Tier 3 fallback."""
    card_id: int
    name: str
    set_code: str
    rarity: str = "Unknown"
    image_id: Optional[int] = None
    variant_id: Optional[str] = None
    score: float = 0.0


class FallbackSuggestion(BaseModel):
    """Optional non-binding suggestion emitted by a Tier 3 FallbackRecognizer."""
    provider: str
    card_name: Optional[str] = None
    set_code: Optional[str] = None
    rarity: Optional[str] = None
    confidence: float = 0.0
    notes: Optional[str] = None


class ScanResult(BaseModel):
    """Final result for consumption by the UI/DB"""
    name: str = "Unknown Card"
    card_id: Optional[int] = None
    set_code: Optional[str] = None
    rarity: str = "Unknown"
    visual_rarity: str = "Common"
    language: str = "EN"
    first_edition: bool = False
    ocr_conf: float = 0.0
    image_path: Optional[str] = None
    image_id: Optional[int] = None
    variant_id: Optional[str] = None
    match_score: int = 0
    ambiguity_flag: bool = False
    candidates: List[Dict[str, Any]] = Field(default_factory=list) # List of potential matches
    placement_index: Optional[int] = None
    retry_review_id: Optional[str] = None
    preview_key: Optional[str] = None
    preview_page: Optional[str] = Field(default=None, exclude=True)
    title_only: bool = False
    hybrid: Optional[Dict[str, Any]] = None
    hybrid_verified: bool = False
    catalog_evidence: Optional[Dict[str, Any]] = None
    uploaded: bool = False
    from_placement: bool = False
    scan_image_path: Optional[str] = None # Path to the temporary warped image
    raw_image_path: Optional[str] = None # Path to the temporary raw image
    # Calibrated per-field confidence & routing metadata (Arch C)
    card_confidence: float = 0.0
    set_code_confidence: float = 0.0
    rarity_confidence: float = 0.0
    art_confidence: float = 0.0
    overall_confidence: float = 0.0
    auto_accept: bool = False
    review_reason: Optional[str] = None
    no_card_detected: bool = False
    exit_tier: int = 0
    orientation_angle: int = 0
    rarity_candidates: List[str] = Field(default_factory=list)
    rarity_margin: float = 0.0
    rarity_auto_accept: bool = False
    edition: str = "Unlimited"
    edition_confidence: float = 0.0
    language_confidence: float = 0.0
    language_source: str = "default"
    alt_art_confidence: float = 0.0
    alt_art_candidates: List[Dict[str, Any]] = Field(default_factory=list)
    frame_count: int = 1
    fallback_suggestion: Optional[Dict[str, Any]] = None
    # For UI display
    raw_ocr: Optional[List[OCRResult]] = None

def require_individual_confirmation(result: dict, reason: str) -> None:
    """Keep the identity, withhold print defaults and prohibit batch acceptance."""
    signal = "Repeated identity" if reason == "same_card_again" else "Recovered scan"
    evidence = result.get("hybrid") or dict(signals=[signal], choices=[], frames=result.get("frame_count", 1),
                                            codes=[], conflict=False)
    evidence = {k: v for k, v in evidence.items() if k != "finish"}
    result.update(ambiguity_flag=True, auto_accept=False, review_reason=reason,
                  hybrid=evidence, hybrid_verified=False, catalog_evidence=None, candidates=[], set_code=None, rarity="Unknown",
                  language="Unknown", edition="Unknown", first_edition=False, image_id=None, variant_id=None,
                  rarity_candidates=[], alt_art_candidates=[], rarity_auto_accept=False)


class ScanDebugReport(BaseModel):
    """Comprehensive state for the Debug Lab"""
    logs: List[str] = Field(default_factory=list)
    queue_len: int = 0
    paused: bool = True
    current_step: str = "Idle"

    captured_image_url: Optional[str] = None
    warped_image_url: Optional[str] = None
    roi_viz_url: Optional[str] = None

    # Intermediate OCR results
    t1_full: Optional[OCRResult] = None # EasyOCR
    t1_crop: Optional[OCRResult] = None
    t2_full: Optional[OCRResult] = None # DocTR
    t2_crop: Optional[OCRResult] = None

    # YOLO Art Match
    art_match_yolo: Optional[Dict[str, Any]] = None
    identity: Optional[Dict[str, Any]] = None  # art verification verdict (#626)

    # Metadata
    preprocessing: str = "classic"
    active_tracks: List[str] = Field(default_factory=list)
    device: str = "cpu"
    exit_tier: int = 0
    orientation_angle: int = 0
    no_card_detected: bool = False
    review_reason: Optional[str] = None

    visual_rarity: str = "Unknown"
    first_edition: bool = False
    card_type: Optional[str] = None # "Spell", "Trap"
    steps: List[ScanStep] = Field(default_factory=list)

    # Final Match Candidates
    match_candidates: List[Dict[str, Any]] = Field(default_factory=list)

class ScanEvent(BaseModel):
    type: str # 'status_update', 'scan_queued', 'scan_finished', 'error'
    data: Dict[str, Any] # Flexible payload
    snapshot: Optional[ScanDebugReport] = None # Include full state snapshot for UI consistency
