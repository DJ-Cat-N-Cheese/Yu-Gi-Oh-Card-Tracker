"""Verified fixes for upstream placeholders, before applying local catalog edits."""

from src.core.models import ApiCard

# (YGOPRODeck passcode, exact English print) -> Konami card ID.
# Each lists Ultra Rare for this code under "Sets" at
# https://www.db.yugioh-card.com/yugiohdb/card_search.action?cid=<ID>&ope=2&request_locale=en
# Titles can change between preview and release. Never infer a finish by title or set.
_BLGG_ULTRA_RARES = {
    (8039562, "BLGG-EN012"): 22197,
    (7917970, "BLGG-EN015"): 22200,
    (53770666, "BLGG-EN027"): 6649,
    (561300, "BLGG-EN030"): 7513,
    (73496100, "BLGG-EN036"): 22313,
    (9591819, "BLGG-EN037"): 22314,
    (35989913, "BLGG-EN038"): 22315,
    (72374522, "BLGG-EN039"): 22316,
    (8778267, "BLGG-EN040"): 22317,
    (7656689, "BLGG-EN042"): 22320,
    (60439482, "BLGG-EN044"): 22322,
    (59011257, "BLGG-EN045"): 22500,
    (95506252, "BLGG-EN046"): 22501,
    (21501961, "BLGG-EN047"): 22502,
    (58995660, "BLGG-EN048"): 22503,
    (94384774, "BLGG-EN049"): 22504,
}
_AFFECTED_IDS = frozenset(card_id for card_id, _ in _BLGG_ULTRA_RARES)


def verified_ultra(card_id: int, code: str) -> bool:
    return (card_id, code) in _BLGG_ULTRA_RARES


def correct_preview_rarities(card: ApiCard) -> None:
    """Keep existing variant IDs so saved inventory still resolves after refresh."""
    if card.id not in _AFFECTED_IDS:
        return
    for printing in card.card_sets:
        if (printing.set_rarity == "New" and not printing.set_rarity_code
                and verified_ultra(card.id, printing.set_code)):
            printing.set_rarity = "Ultra Rare"
            printing.set_rarity_code = "(UR)"
