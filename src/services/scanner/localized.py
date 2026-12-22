"""The language a set code names."""
import re

MODERN = {"EN": "EN", "DE": "DE", "FR": "FR", "IT": "IT", "SP": "ES", "PT": "PT"}
LEGACY = {"E": "EN", "G": "DE", "F": "FR", "I": "IT", "S": "ES", "P": "PT"}
PRINT = re.compile(r"([A-Z0-9]{2,6})-(EN|DE|FR|IT|SP|PT|E|G|F|I|S|P|)([0-9]{2,3})")


def language(code):
    match = PRINT.fullmatch(code)
    return (MODERN | LEGACY).get(match[2]) if match else None
