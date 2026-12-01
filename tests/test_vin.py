import pytest

from app.vin import check_digit, clean_vin, validate_vin, vin_matches


@pytest.mark.parametrize(
    ("vin", "digit"),
    [("1HGCM82633A004352", "3"), ("11111111111111111", "1"), ("1M8GDM9AXKP042788", "X")],
)
def test_check_digit(vin, digit):
    assert check_digit(vin) == digit
    ok, cleaned, problem = validate_vin(vin, require_check_digit=True)
    assert ok and cleaned == vin and problem is None


def test_clean_vin():
    assert clean_vin(" 1hgcm8-2633a 004352 ") == "1HGCM82633A004352"
    assert clean_vin(None) == ""


def test_wrong_length():
    ok, _, problem = validate_vin("1HGCM82633A00435")
    assert not ok and "17" in problem


@pytest.mark.parametrize("bad", ["1HGCM82633A00435I", "1HGCM82633A00435O", "1HGCM82633A00435Q"])
def test_forbidden_letters(bad):
    ok, _, problem = validate_vin(bad)
    assert not ok and "I, O and Q" in problem


def test_symbols_rejected():
    ok, _, problem = validate_vin("1HGCM82633A00435*")
    assert not ok and "invalid characters" in problem


def test_bad_check_digit_is_warning_by_default():
    ok, vin, problem = validate_vin("1HGCM82643A004352")  # position 9 changed
    assert ok and vin == "1HGCM82643A004352"
    assert "Check digit" in problem


def test_bad_check_digit_fails_when_required():
    ok, _, problem = validate_vin("1HGCM82643A004352", require_check_digit=True)
    assert not ok and "Check digit" in problem


TARGET = "1HGCM82633A004352"


@pytest.mark.parametrize(
    ("candidate", "expected"),
    [
        (TARGET, True),
        ("1hgcm82633a004352", True),
        ("1HGCM82633A******", True),
        ("1HGCM82633A####??", True),
        ("1HGCM82633A00__52", True),
        ("1HGCM82633B******", False),  # visible char disagrees
        ("1HGCM82633A*****9", False),  # visible tail disagrees
        ("1HGCM8263*A******", False),  # fewer than 11 visible
        ("1HGCM82633*******", False),  # only 10 visible
        ("1HGCM82633A0043", False),  # wrong length
        ("2HGCM82633A004352", False),
        (None, False),
    ],
)
def test_vin_matches(candidate, expected):
    assert vin_matches(TARGET, candidate) is expected
