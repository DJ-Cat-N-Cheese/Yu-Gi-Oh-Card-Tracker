"""Set codes that only exist as Limited Edition."""
import re

_LIMITED_PREFIXES = re.compile(
    r"^(?:CT\d{2}|TN\d{2}|LC\d{2}|GLD\d|BPT|JUMP|JMP|JMPS|YMP1|MOV2?|MVP1|LART|"
    r"DDS|EDS|FMR|PCY|PCJ|PCK|ROD|SDD|TSC|WC\d{2}|YF\d{2}|YG\d{2}|SP\d+)-"
)
_LIMITED_SUFFIX = re.compile(r"-(?:EN|DE|FR|IT|SP|PT)(?:SE|SP)\d+$")
LIMITED_EDITION_CODES = (_LIMITED_PREFIXES.pattern, _LIMITED_SUFFIX.pattern)  # for the web app, in capital letters


def is_limited_edition_code(code):
    """True for Yu-Gi-Oh TCG sets/promos that are printed exclusively as Limited Edition."""
    if not code:
        return False
    upper = code.strip().upper()
    return bool(_LIMITED_PREFIXES.match(upper) or _LIMITED_SUFFIX.search(upper))
