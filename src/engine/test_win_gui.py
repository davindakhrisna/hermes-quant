"""Unit tests for Win32 helper readback matching rules."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import win_gui


class ReadbackMatchTests(unittest.TestCase):
    def test_match_number_accepts_exact_and_separator_variants(self) -> None:
        self.assertTrue(win_gui.match_number("44100.00", "44100.00"))
        self.assertTrue(win_gui.match_number("44100,00", "44100.00"))
        self.assertTrue(win_gui.match_number("4410000", "44100.00"))
        self.assertTrue(win_gui.match_number("0.01", "0.01"))

    def test_match_number_rejects_wrong_digits_or_empty_expected(self) -> None:
        self.assertFalse(win_gui.match_number("44100.01", "44100.00"))
        self.assertFalse(win_gui.match_number("4410.00", "44100.00"))
        self.assertFalse(win_gui.match_number("", "0.01"))
        self.assertFalse(win_gui.match_number("0.01", ""))
        self.assertFalse(win_gui.match_number("abc", "0.01"))


if __name__ == "__main__":
    unittest.main()
