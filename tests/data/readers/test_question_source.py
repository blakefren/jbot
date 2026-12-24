from datetime import date
import unittest
from unittest.mock import MagicMock, patch, mock_open
from data.readers.question import Question
from data.readers.question_source import (
    StaticQuestionSource,
    GeminiQuestionSource,
    LazyFileQuestionSource,
    SuccotashQuestionSource,
    resolve_news_topic,
)
from src.core.succotash_client import (
    SuccotashDrawResult,
    SuccotashError,
    SuccotashJob,
    SuccotashQuestion,
)
import os


class TestStaticQuestionSource(unittest.TestCase):
    def setUp(self):
        self.questions = [
            Question("Q1", "A1", "C1", 100),
            Question("Q2", "A2", "C2", 200),
        ]
        self.source = StaticQuestionSource("test_static", 50.0, self.questions)

    def test_get_question_returns_random_question(self):
        question = self.source.get_question()
        self.assertIn(question, self.questions)

    def test_get_question_excludes_hashes(self):
        exclude = {str(self.questions[0].id)}
        # Should only return Q2
        for _ in range(10):
            question = self.source.get_question(exclude_hashes=exclude)
            self.assertEqual(question, self.questions[1])

    def test_get_question_exhausted_returns_from_full_pool(self):
        exclude = {str(q.id) for q in self.questions}
        question = self.source.get_question(exclude_hashes=exclude)
        self.assertIn(question, self.questions)

    def test_get_question_empty_pool(self):
        source = StaticQuestionSource("empty", 50.0, [])
        self.assertIsNone(source.get_question())

    def test_default_points_override(self):
        source = StaticQuestionSource(
            "points", 50.0, self.questions, default_points=500
        )
        question = source.get_question()
        self.assertEqual(question.clue_value, 500)


class TestGeminiQuestionSource(unittest.TestCase):
    def setUp(self):
        self.mock_gemini = MagicMock()
        self.source = GeminiQuestionSource(
            "test_gemini", 20.0, self.mock_gemini, difficulty="Medium"
        )

    @patch("builtins.open", new_callable=mock_open, read_data="Prompt template")
    def test_get_question_success(self, mock_file):
        self.mock_gemini.generate_content.return_value = (
            "Riddle: My Riddle\nHint: My Hint\nAnswer: My Answer"
        )

        question = self.source.get_question()

        self.assertIsNotNone(question)
        self.assertEqual(question.question, "My Riddle")
        self.assertEqual(question.answer, "My Answer")
        self.assertEqual(question.hint, "My Hint")
        self.assertTrue(question.category.startswith("Riddle (medium)"))
        self.assertEqual(question.data_source, "gemini_medium")
        self.assertEqual(question.clue_value, 100)  # Default

    @patch("builtins.open", new_callable=mock_open, read_data="Prompt template")
    def test_get_question_with_points(self, mock_file):
        self.mock_gemini.generate_content.return_value = "Riddle: R\nHint: H\nAnswer: A"
        source = GeminiQuestionSource(
            "gemini_points", 20.0, self.mock_gemini, default_points=300
        )
        question = source.get_question()
        self.assertEqual(question.clue_value, 300)

    def test_get_question_no_manager(self):
        source = GeminiQuestionSource("no_manager", 20.0, None)
        self.assertIsNone(source.get_question())

    @patch("builtins.open", side_effect=FileNotFoundError)
    def test_get_question_file_not_found(self, mock_file):
        self.assertIsNone(self.source.get_question())

    @patch("builtins.open", new_callable=mock_open, read_data="Prompt")
    def test_get_question_gemini_failure(self, mock_file):
        self.mock_gemini.generate_content.return_value = None
        self.assertIsNone(self.source.get_question())

    @patch("builtins.open", new_callable=mock_open, read_data="Prompt")
    def test_get_question_parse_error(self, mock_file):
        self.mock_gemini.generate_content.return_value = "Invalid format"
        self.assertIsNone(self.source.get_question())


class TestLazyFileQuestionSource(unittest.TestCase):
    def setUp(self):
        self.questions = [
            Question("Q1", "A1", "C1", 100),
            Question("Q2", "A2", "C2", 200),
        ]
        self.mock_loader = MagicMock(return_value=self.questions)
        self.source = LazyFileQuestionSource(
            "test_lazy", 50.0, self.mock_loader, {"file_path": "/fake/path.csv"}
        )

    def test_loader_not_called_at_init(self):
        """Dataset should not be loaded at construction time."""
        self.mock_loader.assert_not_called()

    def test_get_question_calls_loader(self):
        """get_question() should invoke the loader exactly once per call."""
        self.source.get_question()
        self.mock_loader.assert_called_once_with(file_path="/fake/path.csv")

    def test_loader_called_each_time(self):
        """Each call to get_question() reloads the dataset (no caching)."""
        self.source.get_question()
        self.source.get_question()
        self.assertEqual(self.mock_loader.call_count, 2)

    def test_get_question_returns_question_from_loaded_data(self):
        question = self.source.get_question()
        self.assertIn(question, self.questions)

    def test_get_question_excludes_hashes(self):
        exclude = {str(self.questions[0].id)}
        for _ in range(10):
            question = self.source.get_question(exclude_hashes=exclude)
            self.assertEqual(question, self.questions[1])

    def test_get_question_exhausted_uses_full_pool(self):
        exclude = {str(q.id) for q in self.questions}
        question = self.source.get_question(exclude_hashes=exclude)
        self.assertIn(question, self.questions)

    def test_get_question_empty_loader_returns_none(self):
        source = LazyFileQuestionSource("empty", 50.0, MagicMock(return_value=[]), {})
        self.assertIsNone(source.get_question())

    def test_default_points_override(self):
        source = LazyFileQuestionSource(
            "points", 50.0, self.mock_loader, {}, default_points=999
        )
        question = source.get_question()
        self.assertEqual(question.clue_value, 999)

    def test_loader_kwargs_passed_correctly(self):
        kwargs = {
            "file_path": "/data/test.tsv",
            "difficulty": "medium",
            "final_jeopardy_score": 300,
        }
        source = LazyFileQuestionSource("jeopardy", 75.0, self.mock_loader, kwargs)
        source.get_question()
        self.mock_loader.assert_called_once_with(**kwargs)


class TestSuccotashQuestionSource(unittest.TestCase):
    def setUp(self):
        self.mock_client = MagicMock()

    @staticmethod
    def _raw_question(qid="uuid-1", tier=2, answer="20th Century Fox"):
        return SuccotashQuestion(
            id=qid,
            article_title="Star Wars (film)",
            question_text="Which studio financed Star Wars in 1977?",
            answer=answer,
            alternate_answers=["Twentieth Century-Fox", "Fox"],
            category="FILM HISTORY",
            verbatim_quote="20th Century Fox agreed to finance it.",
            section_title="Production > Development",
            section_url="https://en.wikipedia.org/wiki/Star_Wars_(film)#Development",
            blind_solved=True,
            interestingness=4,
            difficulty_tier=tier,
            difficulty_score=0.36,
            times_served=1,
        )

    def test_bank_draw_maps_tier_1_to_100_and_tier_2_to_200(self):
        source = SuccotashQuestionSource(
            "succotash_easy", 0.0, self.mock_client, difficulty="easy"
        )

        self.mock_client.draw_questions.return_value = SuccotashDrawResult(
            status="ready",
            source="bank",
            questions=[self._raw_question("uuid-t1", tier=1)],
        )
        q1 = source.get_question(exclude_external_ids={"old-b", "old-a"})
        self.assertIsNotNone(q1)
        self.assertEqual(q1.clue_value, 100)
        self.assertEqual(q1.external_id, "uuid-t1")
        self.assertEqual(q1.alternative_answers, ["Twentieth Century-Fox", "Fox"])
        self.assertEqual(q1.data_source, "succotash:succotash_easy")
        self.assertEqual(
            q1.metadata["section_url"],
            "https://en.wikipedia.org/wiki/Star_Wars_(film)#Development",
        )
        self.assertEqual(
            self.mock_client.draw_questions.call_args.kwargs["exclude_ids"],
            ["old-a", "old-b"],
        )

        self.mock_client.draw_questions.return_value = SuccotashDrawResult(
            status="ready",
            source="bank",
            questions=[self._raw_question("uuid-t2", tier=2)],
        )
        q2 = source.get_question()
        self.assertEqual(q2.clue_value, 200)

    def test_category_prefix_and_custom_points_override(self):
        source = SuccotashQuestionSource(
            "news",
            10.0,
            self.mock_client,
            mode="topic",
            topic="December 2026 news",
            category_prefix="In the News",
            points_by_tier={1: 150, 2: 250},
        )
        self.mock_client.draw_questions.return_value = SuccotashDrawResult(
            status="ready",
            source="topic",
            target="December 2026 news",
            questions=[self._raw_question("uuid-news", tier=1)],
        )

        q = source.get_question()
        self.assertEqual(q.category, "In the News | FILM HISTORY")
        self.assertEqual(q.clue_value, 150)
        self.assertEqual(q.metadata["target"], "December 2026 news")
        self.assertEqual(
            self.mock_client.draw_questions.call_args.kwargs["topic"],
            "December 2026 news",
        )

        fixed_source = SuccotashQuestionSource(
            "fixed", 10.0, self.mock_client, default_points=300
        )
        self.assertEqual(fixed_source.get_question().clue_value, 300)

    def test_202_generating_polls_job_and_returns_hydrated_question(self):
        source = SuccotashQuestionSource("succotash_easy", 10.0, self.mock_client)
        self.mock_client.draw_questions.return_value = SuccotashDrawResult(
            status="generating", job_id="job-123", step_label="Queued"
        )
        self.mock_client.wait_for_job.return_value = SuccotashJob(
            job_id="job-123",
            status="succeeded",
            questions=[self._raw_question("uuid-gen", tier=2)],
        )

        q = source.get_question()
        self.assertIsNotNone(q)
        self.assertEqual(q.external_id, "uuid-gen")
        self.mock_client.wait_for_job.assert_called_once()

    def test_soft_targeting_accepts_backfill_and_picks_easiest_candidate(self):
        source = SuccotashQuestionSource(
            "succotash_easy", 10.0, self.mock_client, difficulty="easy"
        )
        self.assertIsNone(source.max_difficulty_tier)
        self.assertEqual(source.poll_timeout, 180.0)

        # Backfilled harder tier is accepted and priced by tier (tier 4 -> 300 pts).
        self.mock_client.draw_questions.return_value = SuccotashDrawResult(
            status="ready",
            difficulty_notice="Backfilled from tier 4",
            questions=[self._raw_question("uuid-hard", tier=4)],
        )
        q_hard = source.get_question()
        self.assertIsNotNone(q_hard)
        self.assertEqual(q_hard.external_id, "uuid-hard")
        self.assertEqual(q_hard.clue_value, 300)

        # When multiple candidates are returned (e.g. from a job), picks the easiest.
        self.mock_client.draw_questions.return_value = SuccotashDrawResult(
            status="generating", job_id="job-multi"
        )
        self.mock_client.wait_for_job.return_value = SuccotashJob(
            job_id="job-multi",
            status="succeeded",
            questions=[
                self._raw_question("uuid-t4", tier=4),
                self._raw_question("uuid-t2", tier=2),
                self._raw_question("uuid-t3", tier=3),
            ],
        )
        q_easiest = source.get_question()
        self.assertEqual(q_easiest.external_id, "uuid-t2")
        self.assertEqual(q_easiest.clue_value, 200)

    def test_explicit_max_difficulty_tier_still_enforces_cap(self):
        source = SuccotashQuestionSource(
            "succotash_strict",
            10.0,
            self.mock_client,
            difficulty="easy",
            max_difficulty_tier=2,
        )
        self.mock_client.draw_questions.return_value = SuccotashDrawResult(
            status="ready",
            difficulty_notice="Backfilled from tier 4",
            questions=[self._raw_question("uuid-hard", tier=4)],
        )

        self.assertIsNone(source.get_question())

    def test_skips_question_matching_local_exclude_hashes(self):
        raw = self._raw_question("uuid-dup", tier=1)
        source = SuccotashQuestionSource("succotash_easy", 10.0, self.mock_client)
        expected_hash = str(source.to_question(raw).id)
        self.mock_client.draw_questions.return_value = SuccotashDrawResult(
            status="ready", questions=[raw]
        )

        self.assertIsNone(source.get_question(exclude_hashes={expected_hash}))

    def test_error_and_missing_config_paths_return_none(self):
        with self.assertRaises(ValueError):
            SuccotashQuestionSource("bad", 1.0, self.mock_client, mode="invalid")

        self.assertIsNone(
            SuccotashQuestionSource("no_client", 1.0, None).get_question()
        )
        self.assertIsNone(
            SuccotashQuestionSource(
                "no_topic", 1.0, self.mock_client, mode="topic"
            ).get_question()
        )
        self.assertIsNone(
            SuccotashQuestionSource(
                "no_art", 1.0, self.mock_client, mode="article"
            ).get_question()
        )
        self.assertIsNone(
            SuccotashQuestionSource(
                "no_date", 1.0, self.mock_client, mode="featured_date"
            ).get_question()
        )

        source = SuccotashQuestionSource("err", 1.0, self.mock_client)
        self.mock_client.draw_questions.side_effect = SuccotashError("down")
        self.assertIsNone(source.get_question())

        self.mock_client.draw_questions.side_effect = None
        self.mock_client.draw_questions.return_value = SuccotashDrawResult(
            status="generating", job_id="job-fail"
        )
        self.mock_client.wait_for_job.return_value = SuccotashJob(
            job_id="job-fail", status="failed", error_message="no articles"
        )
        self.assertIsNone(source.get_question())

        self.mock_client.wait_for_job.side_effect = SuccotashError("timeout")
        self.assertIsNone(source.get_question())

    def test_resolve_news_topic_lookback_and_template(self):
        # Mid-month stays in current month
        self.assertEqual(
            resolve_news_topic(date(2026, 12, 23)),
            ("December 2026 current events", "December 2026"),
        )
        # Early January rolls back across year boundary to December
        self.assertEqual(
            resolve_news_topic(date(2027, 1, 3)),
            ("December 2026 current events", "December 2026"),
        )
        # Boundary: day 7 looks back, day 8 stays in current month
        self.assertEqual(
            resolve_news_topic(date(2026, 5, 7)),
            ("April 2026 current events", "April 2026"),
        )
        self.assertEqual(
            resolve_news_topic(date(2026, 5, 8)),
            ("May 2026 current events", "May 2026"),
        )
        # lookback_days=0 disables lookback; custom template honored
        self.assertEqual(
            resolve_news_topic(
                date(2027, 1, 1), lookback_days=0, topic_template="{month} {year} news"
            ),
            ("January 2027 news", "January 2027"),
        )

    def test_news_mode_resolves_topic_from_target_date_and_formats_category(self):
        source = SuccotashQuestionSource(
            "succotash_news",
            0.0,
            self.mock_client,
            mode="news",
            difficulty="easy",
            category_prefix="In the News",
            news_lookback_days=7,
        )

        # Specific sub-category is appended after the news period header
        raw_science = SuccotashQuestion(
            id="uuid-news-1",
            article_title="Artemis program",
            question_text="Which spacecraft launched in December 2026?",
            answer="Orion",
            category="SCIENCE",
            difficulty_tier=2,
        )
        self.mock_client.draw_questions.return_value = SuccotashDrawResult(
            status="ready",
            source="topic",
            target="December 2026 current events",
            questions=[raw_science],
        )

        q1 = source.get_question(target_date=date(2027, 1, 4))
        self.assertIsNotNone(q1)
        self.assertEqual(
            self.mock_client.draw_questions.call_args.kwargs["topic"],
            "December 2026 current events",
        )
        self.assertEqual(q1.category, "In the News (December 2026) | SCIENCE")
        self.assertEqual(q1.metadata["period_label"], "December 2026")
        self.assertEqual(q1.clue_value, 200)

        # Generic sub-category like "CURRENT EVENTS" is not duplicated
        raw_generic = SuccotashQuestion(
            id="uuid-news-2",
            article_title="December 2026",
            question_text="Who won the election?",
            answer="Candidate X",
            category="CURRENT EVENTS",
            difficulty_tier=1,
        )
        self.mock_client.draw_questions.return_value = SuccotashDrawResult(
            status="ready",
            source="topic",
            questions=[raw_generic],
        )
        q2 = source.get_question(target_date=date(2026, 12, 23))
        self.assertEqual(q2.category, "In the News (December 2026)")
        self.assertEqual(q2.clue_value, 100)
