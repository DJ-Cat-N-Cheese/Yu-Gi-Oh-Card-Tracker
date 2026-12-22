"""Read the set code and the edition line from their known places on a located card.

Two independent readings: the text reader on the straightened lower card, and
a small recognition network that scores the codes this card can carry. The
network is optional. Without it more cards end in review, none is read wrong.
"""
import hashlib
import json
import logging
import os
import re
from collections import Counter
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Set

import cv2
import numpy as np

from .align import CARD_H, CARD_W, rectify
from .catalog import fold
from .readers import Line

logger = logging.getLogger(__name__)

_LOWER_TOP, _LOWER_SCALE = 270, 4.
_STRIP_SCALE = 5.
_CODE_BOX = (176, 275, 248, 297)
_LINK_CODE_BOX = (158, 275, 232, 297)
_EDITION_BOX = (48, 369, 96, 391)
_FREE_CODE = re.compile(r"[A-Z0-9]{3,4}-[A-Z]{2}[0-9O]{3}")


def lower_card(gray, matrix) -> np.ndarray:
    """The straightened lower part with local contrast, ready for the text reader."""
    view = rectify(gray, matrix, (0, _LOWER_TOP, CARD_W, CARD_H), _LOWER_SCALE)
    return cv2.createCLAHE(4, (4, 8)).apply(view)


class LowerCard:
    """What the text reader saw on the lower card, sorted by printed line."""

    def __init__(self, lines: Sequence[Line]):
        self._code = [line for line in lines if line.top <= 28 * _LOWER_SCALE]
        self._footer = [line for line in lines if line.top > 95 * _LOWER_SCALE]

    def known_codes(self, spellings: Iterable[str]) -> Set[str]:
        """Codes of this card that equal a read word, apart from look-alike glyphs."""
        by_fold: Dict[str, List[str]] = {}
        for code in spellings:
            by_fold.setdefault(fold(code), []).append(code)
        found = set()
        for line in self._code:
            for word in (w for reading in line.readings for w in reading.split()):
                match = by_fold.get(fold(word), ())
                if len(match) == 1:
                    found.add(match[0])
        return found

    def free_code(self) -> Optional[str]:
        """A complete code exactly as read, whether or not the catalogue knows it."""
        for line in self._code:
            match = _FREE_CODE.search(line.text.upper())
            if match:
                return match[0]
        return None

    def first_edition(self) -> bool:
        text = " ".join(r for line in self._footer if line.left < 140 * _LOWER_SCALE for r in line.readings)
        return bool(re.search(r"dition|uflage|dizione|dici[oó]n|di[cç][aã]o", text)) and not re.search("imit", text)

    def passcode_digits(self) -> str:
        """Digits at the left end of the footer, where no edition line hides them."""
        text = " ".join(line.text for line in self._footer if line.left < 60 * _LOWER_SCALE)
        match = re.search(r"\d{4,8}", text)
        return match[0] if match else ""


def _log_softmax(raw, floor, temperature):
    raw = raw / temperature
    odds = np.exp(raw - raw.max(1, keepdims=True))
    odds /= odds.sum(1, keepdims=True)
    return np.log((1 - floor) * odds + floor / odds.shape[1])


def ctc_score(log_probs: np.ndarray, symbols: Sequence[int], blank: int) -> float:
    """log P(symbols | picture), summed over all ways to spell them out."""
    if not symbols:
        return float(log_probs[:, blank].sum())
    if len(log_probs) < 2 * len(symbols):
        return -99.
    states = np.full(2 * len(symbols) + 1, blank)
    states[1::2] = symbols
    skip = np.zeros(len(states), bool)
    skip[3::2] = [symbols[i] != symbols[i - 1] for i in range(1, len(symbols))]
    score = np.full(len(states), -np.inf)
    score[0], score[1] = log_probs[0, blank], log_probs[0, states[1]]
    nothing = -np.inf
    for step in log_probs[1:]:
        before = np.concatenate([[nothing], score[:-1]])
        two = np.concatenate([[nothing, nothing], score[:-2]])
        best = np.logaddexp(score, before)
        score = np.where(skip, np.logaddexp(best, two), best) + step[states]
    return float(np.logaddexp(score[-1], score[-2]))


class GlyphNet:
    """docTR's small recognition network, run by OpenCV without torch.

    The weights are not part of this repository. ``prepare`` converts the ones
    docTR has loaded itself; the result is checked by checksum before use.
    """
    WIDTH = 256

    def __init__(self, folder: str):
        info = json.loads(Path(folder, "glyphs.json").read_text(encoding="utf-8"))
        model = Path(folder, "glyphs.onnx").read_bytes()
        if hashlib.sha256(model).hexdigest() != info["sha256"]:
            raise ValueError("small print network does not match its checksum")
        self._symbols = {char: i for i, char in enumerate(info["vocabulary"])}
        self._blank = len(info["vocabulary"])
        self._mean = np.float32(info["mean"])[:, None, None]
        self._std = np.float32(info["std"])[:, None, None]
        self._net = cv2.dnn.readNetFromONNX(np.frombuffer(model, np.uint8))

    @classmethod
    def load(cls, folder: str) -> Optional["GlyphNet"]:
        try:
            return cls(folder)
        except (OSError, ValueError, KeyError, cv2.error) as exc:
            logger.info("Small print network not used (%s)", type(exc).__name__)
            return None

    def _raw(self, crop: np.ndarray) -> np.ndarray:
        height, width = crop.shape
        width = min(self.WIDTH, max(32, round(width * 32 / height)))
        small = cv2.resize(crop, (width, 32), interpolation=cv2.INTER_AREA)
        canvas = np.full((32, self.WIDTH), float(np.median(small)), np.float32)
        canvas[:, :width] = small
        picture = (np.repeat(canvas[None], 3, 0) / 255 - self._mean) / self._std
        self._net.setInput(picture[None].astype(np.float32))
        output = self._net.forward().reshape(-1, self._blank + 1)
        return output[:max(4, round(width / 4) + 2)]

    def advantage(self, crops: Sequence[np.ndarray], texts: Iterable[str], *,
                  temperature: float, floor: float = .001, worst: float = -20.) -> Dict[str, float]:
        """How well each text explains the best crop, compared with the best free reading (about 0)."""
        views = [_log_softmax(self._raw(crop), floor, temperature) for crop in crops]
        free = [float(view.max(1).sum()) for view in views]
        return {text: max(worst, max((ctc_score(view, [self._symbols[c] for c in text], self._blank) - top
                                      for view, top in zip(views, free)), default=worst))
                for text in texts if all(c in self._symbols for c in text)}


def _normalize(strip):
    strip = strip.astype(np.float32)
    strip = strip - cv2.GaussianBlur(strip, (0, 0), 18)
    low, high = np.percentile(strip, (2, 98))
    return np.clip((strip - low) * 255 / max(6, high - low), 0, 255)


def _trim(line):
    """Cut to the inked columns. The left end moves with the length of the set prefix."""
    ink = np.abs(cv2.Sobel(line, cv2.CV_32F, 1, 0)).mean(0)
    ink = cv2.blur(ink[None], (25, 1))[0]
    columns = np.flatnonzero(ink > .45 * np.percentile(ink, 80))
    if len(columns) < 20:
        return line
    run = max(np.split(columns, np.flatnonzero(np.diff(columns) > 30) + 1), key=len)
    return line[:, max(0, run[0] - 4):run[-1] + 5] if len(run) > 60 else line


def line_crops(gray, matrix, field: str, link: bool = False) -> List[np.ndarray]:
    """A few tight crops of one printed line, most likely one first."""
    box = _EDITION_BOX if field == "edition" else _LINK_CODE_BOX if link else _CODE_BOX
    strip = rectify(gray, matrix, box, _STRIP_SCALE)
    edges = np.abs(np.diff(strip.astype(np.float32), axis=1))
    rows = np.minimum(edges, np.percentile(edges, 99)).mean(1)
    height = int(5.5 * _STRIP_SCALE)
    top = int(np.convolve(rows, np.ones(height), "valid").argmax())
    crops = []
    for offset in (0, -4, 4):
        start = max(0, top - 3 + offset)
        line = strip[start:start + height + 6]
        if len(line) > 10:
            line = _normalize(line)
            crops.append(_trim(line))
            if not offset:
                crops.append(line)
    return crops


class PrintEvidence:
    """Everything read about the printing of one placed card, added up over its pictures."""
    # Fixed on three recorded sessions (research round 1). Units: log likelihood.
    CODE_MARGIN, CODE_FIT, EDITION_MARGIN, READ_BONUS = 8., -9., 8., 12.
    ABSENT_READS = 2
    # Pictures of a card lying still repeat the same error. Beyond this many they refine the
    # average but add no weight, so waiting never turns a doubtful code into a certain one.
    MAX_WEIGHT = 6

    def __init__(self, spellings: Dict[str, str], link: bool, net: Optional[GlyphNet]):
        self.spellings, self._link, self._net = spellings, link, net
        self.scores = dict.fromkeys(spellings, 0.)
        self.reads: Counter = Counter()
        self.free: Counter = Counter()
        self.pictures = 0
        self._best_fit = -99.
        self._edition = 0.
        self._edition_read = False
        self._absent = 0

    def __getstate__(self):
        return {**self.__dict__, "_net": None}      # the network is loaded, never sent

    def connect(self, net: Optional[GlyphNet], spellings: Dict[str, str]) -> None:
        """Go on with this evidence after a restart. Codes new in the catalogue start without any."""
        self._net, self.spellings = net, spellings
        lowest = min(self.scores.values(), default=0.)
        self.scores = {code: self.scores.get(code, lowest) for code in spellings}

    def add_whole_read(self, lines: Sequence[Line]) -> None:
        """A code readable in the unstraightened picture counts as one more reading."""
        by_fold: Dict[str, List[str]] = {}
        for code in self.spellings:
            by_fold.setdefault(fold(code), []).append(code)
        seen = {fold(word) for line in lines for reading in line.readings for word in reading.split()}
        self.reads.update(by_fold[word][0] for word in seen if len(by_fold.get(word, ())) == 1)

    def add(self, gray, matrix, reader, card_ids: Sequence[int]) -> None:
        self.pictures += 1
        lower = LowerCard(reader.read(lower_card(gray, matrix)))
        found = lower.known_codes(self.spellings)
        self.reads.update(found)
        free = lower.free_code()
        if free:
            self.free[free] += 1
        if lower.first_edition():
            self._edition_read = True
        if self._net is not None and self.spellings:
            crops = line_crops(gray, matrix, "code", self._link)[:1 if found else 3]
            values = self._net.advantage(crops, self.spellings, temperature=2.)
            for code, value in values.items():
                self.scores[code] += value
            self._best_fit = max([self._best_fit, *values.values()])
        edition = 0.
        if self._net is not None and not self._edition_read:
            values = self._net.advantage(line_crops(gray, matrix, "edition")[:1], ("Edition", "Auflage", ""),
                                         temperature=1.5, worst=-200.)
            edition = max(values["Edition"], values["Auflage"]) - values[""]
            self._edition += edition
        # "No edition line" is only believed where the darker, smaller number next to it was readable.
        digits = lower.passcode_digits()
        if (not self._edition_read and edition < 0 and len(digits) >= 6
                and any(digits in f"{card_id:08}" for card_id in card_ids)):
            self._absent += 1

    def ranking(self) -> List[tuple]:
        weight = min(1., self.MAX_WEIGHT / max(1, self.pictures))
        total = {code: weight * score + self.READ_BONUS * self.reads[code] for code, score in self.scores.items()}
        return sorted(total.items(), key=lambda item: (-item[1], item[0]))

    def unknown_code(self) -> Optional[str]:
        """A code read the same way twice that this card does not have in the catalogue."""
        known = {fold(code) for code in self.spellings}
        for code, count in self.free.most_common():
            if count >= 2 and fold(code) not in known:
                return code
        return None

    def code(self) -> Optional[str]:
        """The one code the evidence supports, or None. Never the least bad of several."""
        ranking = self.ranking()
        if not ranking or self.unknown_code():
            return None
        code, score = ranking[0]
        others = {c for c, n in self.reads.items() if n and c != code}
        margin = score - ranking[1][1] if len(ranking) > 1 else 99.
        seen = self.reads[code]
        fits = self.pictures and self._net is not None and self._best_fit > self.CODE_FIT
        if margin <= self.CODE_MARGIN or others and seen < 3:
            return None
        return code if seen >= 2 or fits else None

    def first_edition(self) -> Optional[bool]:
        if self._edition_read or self._edition * min(1., self.MAX_WEIGHT / max(1, self.pictures)) >= self.EDITION_MARGIN:
            return True
        return False if self._absent >= self.ABSENT_READS else None


def prepare(folder: str) -> bool:
    """Convert docTR's installed recognition network once. Needs torch; run it in a separate process."""
    import torch
    from doctr.models import ocr_predictor

    network = ocr_predictor(det_arch="db_resnet50", reco_arch="crnn_vgg16_bn",
                            pretrained=True).reco_predictor.model.eval()

    class Plain(torch.nn.Module):
        def __init__(self, inner):
            super().__init__()
            self.inner = inner

        def forward(self, picture):
            features = self.inner.feat_extractor(picture)
            channels, height, width = features.shape[1:]
            features = features.reshape(-1, height * channels, width).transpose(1, 2)
            return self.inner.linear(self.inner.decoder(features)[0])

    target = Path(folder)
    target.mkdir(parents=True, exist_ok=True)
    part = target / "glyphs.onnx.part"
    torch.onnx.export(Plain(network).cpu(), torch.zeros(1, 3, 32, GlyphNet.WIDTH), str(part),
                      input_names=["picture"], output_names=["letters"], opset_version=13, dynamo=False)
    info = dict(vocabulary=network.vocab, mean=list(network.cfg["mean"]), std=list(network.cfg["std"]),
                source=network.cfg["url"], sha256=hashlib.sha256(part.read_bytes()).hexdigest())
    os.replace(part, target / "glyphs.onnx")
    Path(target, "glyphs.json").write_text(json.dumps(info), encoding="utf-8")
    return True
