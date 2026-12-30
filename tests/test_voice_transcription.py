from __future__ import annotations

import unittest

from scripts.voice_transcription import MAX_VOICE_BYTES, validate_voice_payload


class VoicePayloadTests(unittest.TestCase):
    def test_empty_payload_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "пустое"):
            validate_voice_payload(b"")

    def test_valid_payload_is_accepted(self) -> None:
        validate_voice_payload(b"ogg-opus-data")

    def test_oversized_payload_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "большой"):
            validate_voice_payload(b"x" * (MAX_VOICE_BYTES + 1))


if __name__ == "__main__":
    unittest.main()
