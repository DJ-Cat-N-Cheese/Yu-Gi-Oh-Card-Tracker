"""Constrain printing hypotheses to the foreground identity before OCR retries."""
import re

# Ordinal evidence points, not probabilities. One contribution per physical
# region. Exact and approximate readings of the same title never stack.
POINTS = {"title": 4, "similar title": 2, "passcode": 5, "stats + effect": 2, "code": 3}


def identity_points(signals):
    owners = set().union(*(signals[k] for k in POINTS))
    def score(cid):
        return (max((POINTS[k] for k in ("title", "similar title") if cid in signals[k]), default=0)
                + sum(POINTS[k] for k in ("passcode", "stats + effect", "code") if cid in signals[k]))
    return sorted(((cid, score(cid)) for cid in owners), key=lambda row: (-row[1], row[0]))



class PrintRank:
    def __init__(self, catalog, signals, codes):
        # A fuzzy title can only nominate an identity with an independent serial.
        heading = signals["title"] or (signals["similar title"] & signals["passcode"])
        self.owner = next(iter(heading)) if len(heading) == 1 else None
        self.native = frozenset(codes)
        self.printings = frozenset(catalog.codes_by_card.get(self.owner, ()))
        self.serial = signals["passcode"] == {self.owner}

    def resolve(self, evidence, cid):
        if not self.printings or cid != self.owner or evidence.needs_local_review():
            return {}
        # Group by source, not count. A dozen enhancements cannot overturn the
        # primary title, or arbitrate between two real printings of this card.
        for key in ("title", "stats + effect", "passcode"):
            if evidence.signals[key] - {cid}:
                return {}
        observed = evidence.codes | evidence._prior_codes
        matches = self.printings & observed
        if not matches and len(observed) == 1:
            token = next(iter(observed))
            family, _, suffix = token.partition("-")
            if suffix.startswith("EN") and token in self.native:
                family_codes = [c for c in self.printings if c.startswith(family + "-EN")]
                if len(family_codes) == 1:
                    return {"catalog_print_hint": family_codes[0]}
        if len(matches) != 1:
            return {}
        code = next(iter(matches))
        if (code not in evidence.codes or not re.fullmatch(r"[A-Z0-9]{2,6}-EN\d{3}", code)
                or {r[0] for r in evidence.catalog.prints.get(code, ())} != {cid}):
            return {}
        for other in observed - {code}:
            # One uncertain digit, same family and language. Never collapse
            # competing codes for this identity or invent a missing digit.
            if (other[:-3] != code[:-3] or not re.fullmatch("[0-9O]{3}", other[-3:])
                    or sum(a != b for a, b in zip(other[-3:], code[-3:])) != 1
                    or ("O" in other[-3:] and evidence.catalog.prints.get(other))
                    or any(r[0] == cid for r in evidence.catalog.prints.get(other, ()))):
                return {}
        # Eligibility for an independent spatial check, never authority to add.
        ranking = identity_points(evidence.signals)
        margin = ranking[0][1] - (ranking[1][1] if len(ranking) > 1 else 0)
        eligible = (ranking[0][0] == cid and margin >= POINTS["passcode"]
                    and not (evidence.signals["similar title"] - {cid})
                    and self.serial and code in self.native and not evidence.model
                    and not evidence.signals.get("model"))
        return {"ranked_print": code, "ranked_print_auto": eligible,
                "identity_points": ranking[:3], "identity_margin": margin}
