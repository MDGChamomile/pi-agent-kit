"""The README must state the limits that the scripts enforce."""
from pathlib import Path
import unittest

from support import session_common, session_masking, session_recall, session_search

README = Path(__file__).parents[1] / "README.md"
WORDS = {3: "three", 5: "five", 8: "eight"}


class DocumentedLimitTests(unittest.TestCase):
    def test_readme_states_the_enforced_limits(self):
        search, recall = session_search, session_recall
        self.assertEqual(search.MAX_ROLE_KEY_CHARS, search.MAX_SKILL_KEY_CHARS, "the README states one shared limit")
        readme = README.read_text(encoding="utf-8")
        for phrase in (
            f"A batch accepts 1–{search.MAX_BATCH_FILTERS} JSON objects of up to {search.MAX_BATCH_FILTER_CHARS:,} characters each",
            f"arrays of up to {search.MAX_BATCH_FILTER_VALUES} strings, each up to {search.MAX_BATCH_FILTER_VALUE_CHARS} characters",
            f"up to {search.MAX_ROLE_KEY_CHARS} characters for roles and skills and {search.MAX_TOOL_KEY_CHARS} for tools",
            f"Supply one to {WORDS[recall.MAX_TERMS]} distinct terms of {recall.MIN_TERM_CHARS}–{recall.MAX_TERM_CHARS} characters",
            f"Overlapping windows are merged up to {WORDS[recall.MAX_MESSAGES_PER_WINDOW]} messages",
            f"capped at {WORDS[recall.MAX_WINDOWS]} windows, {recall.MAX_MESSAGE_CHARS} characters per message, "
            f"and {recall.MAX_TOTAL_EVIDENCE_CHARS:,} evidence characters overall",
            f"Up to {session_common.MAX_WARNING_ITEMS} file-path details",
            f"Each aggregate snippet stays within {session_masking.MAX_EVIDENCE_CHARS} characters",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, readme)


if __name__ == "__main__":
    unittest.main()
