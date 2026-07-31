import re

_VALID_PLATE_RE = re.compile(r"^[A-Z0-9]{3,10}$")


def normalize_text(text):
	"""Uppercase and strip anything that is not alphanumeric."""
	if not text:
		return ""
	cleaned = re.sub(r"[^A-Za-z0-9]", "", text).upper()
	if _VALID_PLATE_RE.match(cleaned):
		return cleaned
	return ""


class OcrEngine:
	def __init__(self, config):
		self.config = config
		self._reader = None

	def _get_reader(self):
		if self._reader is None:
			from easyocr import Reader

			self._reader = Reader([self.config.ocr_language], gpu=False)
		return self._reader

	def read(self, image):
		reader = self._get_reader()
		results = reader.readtext(image, detail=1, paragraph=False)
		best_text = None
		best_confidence = 0.0
		for _, text, confidence in results:
			normalized = normalize_text(text)
			if not normalized:
				continue
			if best_text is None or confidence > best_confidence:
				best_text = normalized
				best_confidence = confidence
		if best_text is None or best_confidence < self.config.ocr_min_confidence:
			return None, 0.0
		return best_text, round(float(best_confidence), 4)
