from __future__ import annotations

import unittest

from mail_rag.mimeparse import parse_message


def _string_values(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for nested in value.values():
            yield from _string_values(nested)
    elif isinstance(value, (list, tuple)):
        for nested in value:
            yield from _string_values(nested)


class ParseMessageTests(unittest.TestCase):
    def test_removes_nuls_from_all_parsed_text_and_preserves_raw_bytes(self):
        raw = (
            b"From: Bad\x00 Sender <sender@example.com>\r\n"
            b"To: Recipient <recipient@example.com>\r\n"
            b"Subject: subject\x00 text\r\n"
            b"List-ID: newsletter\x00 name <news.example.com>\r\n"
            b"List-Unsubscribe: <https://example.com/unsubscribe?token=a\x00b>\r\n"
            b"MIME-Version: 1.0\r\n"
            b'Content-Type: multipart/mixed; boundary="message-boundary"\r\n'
            b"\r\n"
            b"--message-boundary\r\n"
            b"Content-Type: text/plain; charset=utf-8\r\n"
            b"\r\n"
            b"plain\x00 body https://example.com/path\x00tail\r\n"
            b"--message-boundary\r\n"
            b"Content-Type: text/html; charset=utf-8\r\n"
            b"\r\n"
            b'<a href="https://example.com/link">html\x00 label</a>\r\n'
            b"--message-boundary\r\n"
            b"Content-Type: application/octet-stream\r\n"
            b'Content-Disposition: attachment; filename="attach\x00ment.txt"\r\n'
            b"Content-ID: <cid\x00one>\r\n"
            b"\r\n"
            b"binary\x00payload\r\n"
            b"--message-boundary--\r\n"
        )
        original_raw = bytes(raw)

        parsed = parse_message(raw)

        self.assertTrue(all("\x00" not in value for value in _string_values(parsed)))
        self.assertEqual(parsed["subject"], "subject text")
        self.assertIn("plain body", parsed["body_text"])
        self.assertIn("html label", parsed["body_html"])
        self.assertEqual(raw, original_raw)


if __name__ == "__main__":
    unittest.main()
