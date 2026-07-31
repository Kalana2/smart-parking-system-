from ocr import normalize_text


def test_keeps_uppercase_alphanumeric():
	assert normalize_text("ABC-123") == "ABC123"
	assert normalize_text("abc 123") == "ABC123"
	assert normalize_text("AB-12-CD") == "AB12CD"


def test_strips_symbols():
	assert normalize_text("A|3C-123") == "A3C123"
	assert normalize_text("a.b c!") == "ABC"


def test_rejects_too_short():
	assert normalize_text("A1") == ""


def test_rejects_too_long():
	assert normalize_text("A" * 11) == ""


def test_rejects_empty():
	assert normalize_text("") == ""
	assert normalize_text(None) == ""
	assert normalize_text("---") == ""
