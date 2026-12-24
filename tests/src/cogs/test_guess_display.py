import unittest

from data.readers.question import Question
from src.core.guess_display import (
    format_guesses,
    format_question_source,
    has_question_citation,
    truncate_discord_text,
)


class TestGuessDisplay(unittest.TestCase):
    def test_format_guesses(self):
        self.assertEqual(
            format_guesses(
                [
                    {"guess_text": "Banana"},
                    {"guess_text": "Apple"},
                    {"guess_text": "apple"},
                ]
            ),
            "1. apple\n2. banana",
        )
        self.assertEqual(format_guesses([]), "No guesses yet.")

    def test_truncate_at_discord_limits(self):
        for limit in (100, 2000):
            with self.subTest(limit=limit):
                self.assertEqual(truncate_discord_text("x" * limit, limit), "x" * limit)
                result = truncate_discord_text("x" * (limit + 1), limit)
                self.assertLessEqual(len(result), limit)
                self.assertTrue(result.endswith("\n... (truncated)"))

    def test_truncate_counts_astral_characters_conservatively(self):
        text = "\U0001f600" * 51
        result = truncate_discord_text(text, 100)
        self.assertLessEqual(len(result.encode("utf-16-le")) // 2, 100)
        self.assertTrue(result.endswith("\n... (truncated)"))

    def test_has_question_citation_and_format_question_source(self):
        plain = Question("Q?", "A", "Jeopardy", metadata={"air_date": "2020-01-01"})
        self.assertFalse(has_question_citation(plain))
        self.assertEqual(
            format_question_source(plain),
            "No source citation is available for this question.",
        )

        cited = Question(
            "Which studio distributed Star Wars?",
            "20th Century Fox",
            "FILM HISTORY",
            metadata={
                "article_title": "Star Wars (film)",
                "section_title": "Production > Development",
                "verbatim_quote": "20th Century Fox agreed to finance the film.",
                "section_url": "https://en.wikipedia.org/wiki/Star_Wars_(film)#Development",
            },
        )
        self.assertTrue(has_question_citation(cited))
        rendered = format_question_source(cited)
        self.assertIn("**Star Wars (film)** — Production > Development", rendered)
        self.assertIn('> "20th Century Fox agreed to finance the film."', rendered)
        self.assertIn(
            "[Read on Wikipedia](<https://en.wikipedia.org/wiki/Star_Wars_(film)#Development>)",
            rendered,
        )

        article_only = Question(
            "Q?", "A", "Cat", metadata={"article_title": "Solar System"}
        )
        self.assertTrue(has_question_citation(article_only))
        self.assertIn("**Solar System**", format_question_source(article_only))
        self.assertNotIn("Read on Wikipedia", format_question_source(article_only))

        section_only = Question(
            "Q?",
            "A",
            "Cat",
            metadata={"section_title": "Early life", "verbatim_quote": "Quote"},
        )
        self.assertIn("**Early life**", format_question_source(section_only))
