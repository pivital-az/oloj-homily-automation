"""Unit tests for transcript cleanup (src/cleanup.py).

Layer 1 (join repair) and the fidelity gate are pure; the LLM layer
is tested through a stubbed polish_paragraphs so no Ollama server is
needed. The invariant under test throughout: cleanup may change
punctuation, capitalization, and paragraphing - never the words.
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import cleanup
from cleanup import clean_paragraphs, fidelity_ok, repair_segments
from config import Settings


def seg(text, start=0.0, end=5.0):
    return {"start": start, "end": end, "text": text, "no_speech_prob": 0.0}


SEGMENTS = [
    seg("So we may describe wisdom also as a perspective", 0.0, 5.0),
    seg("More, the highest perspective, looking at the world God made. "
        "And so we trust in God.", 5.0, 12.0),
    seg("who has given us the logos, the wisdom of God for our lives.",
        12.0, 18.0),
]


class JoinRepairTests(unittest.TestCase):
    def test_mid_sentence_capital_lowered_at_join(self):
        out = repair_segments(SEGMENTS)
        self.assertTrue(out[1]["text"].startswith("more, the highest"))

    def test_sentence_initial_lowercase_capitalized_at_join(self):
        out = repair_segments(SEGMENTS)
        self.assertTrue(out[2]["text"].startswith("Who has given us"))

    def test_capital_kept_at_real_sentence_boundary(self):
        out = repair_segments([seg("We thank God."), seg("Today we gather.")])
        self.assertTrue(out[1]["text"].startswith("Today"))

    def test_names_protected_mid_sentence(self):
        out = repair_segments([seg("We trust in"), seg("God who made us.")])
        self.assertTrue(out[1]["text"].startswith("God"))
        out = repair_segments([seg("as"), seg("Jesus himself taught us.")])
        self.assertTrue(out[1]["text"].startswith("Jesus"))
        out = repair_segments([seg("and"), seg("I will follow.")])
        self.assertTrue(out[1]["text"].startswith("I"))

    def test_all_caps_token_protected(self):
        out = repair_segments([seg("the teaching of Vatican"),
                               seg("II, the council, guides us.")])
        self.assertTrue(out[1]["text"].startswith("II,"))

    def test_space_before_punctuation_removed(self):
        out = repair_segments([seg("Hello , world .")])
        self.assertEqual(out[0]["text"], "Hello, world.")

    def test_raw_segments_not_mutated(self):
        original = [dict(s) for s in SEGMENTS]
        repair_segments(SEGMENTS)
        self.assertEqual(SEGMENTS, original)


class FidelityGateTests(unittest.TestCase):
    RAW = ("So we may describe wisdom also as a perspective more, the "
           "highest perspective, looking at the world God made.")

    def test_punctuation_only_change_passes(self):
        polished = ("So we may describe wisdom, also, as a perspective — "
                    "more: the highest perspective. Looking at the world "
                    "God made!")
        self.assertTrue(fidelity_ok(self.RAW, polished))

    def test_rewording_rejected(self):
        polished = ("In this homily we learn that wisdom comes from "
                    "above and transforms every human heart completely.")
        self.assertFalse(fidelity_ok(self.RAW, polished))

    def test_summarised_text_rejected(self):
        self.assertFalse(fidelity_ok(self.RAW, "Wisdom is a perspective."))

    def test_empty_polish_rejected(self):
        self.assertFalse(fidelity_ok(self.RAW, "   "))


class CleanParagraphsTests(unittest.TestCase):
    def test_join_repair_only_when_ollama_off(self):
        paragraphs, method = clean_paragraphs(Settings(), SEGMENTS)
        self.assertEqual(method, "join-repair")
        joined = " ".join(paragraphs)
        self.assertIn("perspective more, the highest", joined)
        self.assertIn("Who has given us the logos", joined)

    def test_polish_not_called_when_cleanup_disabled(self):
        settings = Settings()
        settings.enable_ollama = True
        settings.enable_transcript_cleanup = False
        with mock.patch.object(cleanup, "polish_paragraphs") as polish:
            _, method = clean_paragraphs(settings, SEGMENTS)
        polish.assert_not_called()
        self.assertEqual(method, "join-repair")

    def test_faithful_polish_accepted(self):
        settings = Settings()
        settings.enable_ollama = True
        base, _ = clean_paragraphs(Settings(), SEGMENTS)
        fixed = [p.replace("God made. And so", "God made, and so")
                 for p in base]
        with mock.patch.object(cleanup, "polish_paragraphs",
                               return_value=fixed):
            paragraphs, method = clean_paragraphs(settings, SEGMENTS)
        self.assertEqual(method, "llm-polish")
        self.assertEqual(paragraphs, fixed)

    def test_rewording_polish_rejected(self):
        settings = Settings()
        settings.enable_ollama = True
        inventive = ["In this homily we learn that wisdom comes from "
                     "above and transforms every human heart."]
        with mock.patch.object(cleanup, "polish_paragraphs",
                               return_value=inventive):
            paragraphs, method = clean_paragraphs(settings, SEGMENTS)
        self.assertTrue(method.startswith("join-repair (polish rejected"))
        self.assertNotEqual(paragraphs, inventive)

    def test_unavailable_polish_falls_back(self):
        settings = Settings()
        settings.enable_ollama = True
        with mock.patch.object(cleanup, "polish_paragraphs",
                               return_value=None):
            _, method = clean_paragraphs(settings, SEGMENTS)
        self.assertEqual(method, "join-repair (polish unavailable)")


if __name__ == "__main__":
    unittest.main()
