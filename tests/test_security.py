import pytest

from uas.security import CODE_LETTERS, new_code, read_code


def test_new_codes_are_random_and_readable():
    codes = {new_code() for _ in range(100)}
    assert len(codes) == 100
    assert all(len(code) == 19 and read_code(code) == code.replace("-", "") for code in codes)
    assert len(CODE_LETTERS) == 32


def test_code_forgives_typing_habits():
    assert read_code(" k7qf-oil2 3456 789a ") == "K7QF01123456789A"


@pytest.mark.parametrize("text", ["", "1234", "K7QF-0112-3456-789", "K7QF-0112-3456-789AB", "K7QF-0112-3456-789U"])
def test_other_texts_are_no_codes(text):
    with pytest.raises(ValueError):
        read_code(text)
