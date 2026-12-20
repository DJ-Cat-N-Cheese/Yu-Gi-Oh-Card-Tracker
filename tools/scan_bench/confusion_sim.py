"""Simulated look-alike misreads of every real catalog code (#666).

    python -m tools.scan_bench.confusion_sim

For each real print code, one glyph is swapped for a look-alike (not the number's
leading-zero O case, which #665 owns). The misread is resolved against the catalog:
corrected to the true code, corrected to a wrong code, ambiguous (review) or unknown.
"""
import asyncio
import collections
import random

from src.services.scanner.ocr_confusion import LOOKALIKE, correct_code


def main():
    from src.services.ygo_api import ygo_service

    codes = set()
    for lang in ("en", "de", "fr", "it", "pt"):
        for c in asyncio.run(ygo_service.load_card_database(lang)):
            codes.update(s.set_code.strip().upper() for s in c.card_sets or () if s.set_code)
    rng = random.Random(666)
    out = collections.Counter()
    examples = collections.defaultdict(list)
    for code in sorted(codes):
        slots = [(i, alt) for i, ch in enumerate(code) for alt in LOOKALIKE.get(ch, ())
                 if not (i == len(code) - 3 and ch == "0" and alt == "O")]
        rng.shuffle(slots)
        for i, alt in slots:
            read = code[:i] + alt + code[i + 1:]
            if read in codes:
                continue
            fix = correct_code(read, codes.__contains__)
            key = fix.status if fix.status != "corrected" else ("corrected right" if fix.value == code else "corrected WRONG")
            out[key] += 1
            if len(examples[key]) < 3:
                examples[key].append((read, fix.value, fix.options))
            break
    print(f"{len(codes)} real codes, one look-alike misread each:", dict(out))
    for k, v in examples.items():
        print(k, v)


if __name__ == "__main__":
    main()
