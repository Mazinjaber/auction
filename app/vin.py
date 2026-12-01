"""VIN cleaning, validation (incl. North American check digit) and matching."""

from __future__ import annotations

import re

VIN_LENGTH = 17
VALID_CHARS = re.compile(r"^[A-HJ-NPR-Z0-9]{17}$")
MASK_CHARS = frozenset("*#?_")
MIN_VISIBLE_PREFIX = 11  # positions 1-11 must be visible for a masked match

_TRANSLIT = {
    **{str(d): d for d in range(10)},
    "A": 1, "B": 2, "C": 3, "D": 4, "E": 5, "F": 6, "G": 7, "H": 8,
    "J": 1, "K": 2, "L": 3, "M": 4, "N": 5, "P": 7, "R": 9,
    "S": 2, "T": 3, "U": 4, "V": 5, "W": 6, "X": 7, "Y": 8, "Z": 9,
}  # fmt: skip
_WEIGHTS = (8, 7, 6, 5, 4, 3, 2, 10, 0, 9, 8, 7, 6, 5, 4, 3, 2)


def clean_vin(raw: str | None) -> str:
    """Uppercase and strip whitespace and dashes."""
    if not raw:
        return ""
    return re.sub(r"[\s\-]+", "", str(raw)).upper()


def check_digit(vin: str) -> str:
    """Compute the North American check digit (position 9) for a 17-char VIN."""
    total = sum(_TRANSLIT[ch] * w for ch, w in zip(vin, _WEIGHTS, strict=True))
    rem = total % 11
    return "X" if rem == 10 else str(rem)


def validate_vin(
    raw: str | None, require_check_digit: bool = False
) -> tuple[bool, str, str | None]:
    """Return (ok, cleaned_vin, problem).

    A bad check digit is only a warning (problem set, ok=True) unless
    `require_check_digit` is True. Imported vehicles often don't use it.
    """
    vin = clean_vin(raw)
    if len(vin) != VIN_LENGTH:
        return False, vin, f"VIN must be exactly 17 characters (got {len(vin)})."
    if not VALID_CHARS.match(vin):
        bad = sorted({c for c in vin if not re.match(r"[A-HJ-NPR-Z0-9]", c)})
        hint = " (I, O and Q are never used in VINs)" if set(bad) & {"I", "O", "Q"} else ""
        return False, vin, f"VIN has invalid characters: {', '.join(bad)}{hint}."
    expected = check_digit(vin)
    if vin[8] != expected:
        problem = (
            f"Check digit mismatch: position 9 is '{vin[8]}', expected '{expected}'. "
            "Normal for some imported vehicles; double-check for typos."
        )
        return (not require_check_digit), vin, problem
    return True, vin, None


def is_masked(candidate: str) -> bool:
    return any(c in MASK_CHARS for c in candidate)


def vin_matches(target: str | None, candidate: str | None) -> bool:
    """Exact match, or a masked match where auctions hide characters with * # ? _.

    A masked VIN matches only if positions 1-11 are all visible and every
    visible character equals the target's character at the same position.
    """
    t, c = clean_vin(target), clean_vin(candidate)
    if len(t) != VIN_LENGTH or len(c) != VIN_LENGTH:
        return False
    if t == c:
        return True
    if not is_masked(c):
        return False
    if any(ch in MASK_CHARS for ch in c[:MIN_VISIBLE_PREFIX]):
        return False
    return all(cc in MASK_CHARS or cc == tc for tc, cc in zip(t, c, strict=True))
