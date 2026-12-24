from abc import ABC, abstractmethod
from collections.abc import Callable
from datetime import date, timedelta
from typing import Optional
from data.readers.question import Question
import random
import logging
import os

# Project root for file paths
_PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


class QuestionSource(ABC):
    """
    Abstract base class for a source of questions.
    """

    def __init__(self, name: str, weight: float, default_points: int | None = None):
        self.name = name
        self.weight = weight
        self.default_points = default_points

    @abstractmethod
    def get_question(
        self,
        exclude_hashes: set[str] = None,
        previous_answers: list[str] = None,
        exclude_external_ids: set[str] | None = None,
        target_date: date | None = None,
    ) -> Question | None:
        """
        Retrieves a question from this source.
        """
        pass


class StaticQuestionSource(QuestionSource):
    """
    A source that selects from a pre-loaded list of questions.
    """

    def __init__(
        self,
        name: str,
        weight: float,
        questions: list[Question],
        default_points: int | None = None,
    ):
        super().__init__(name, weight, default_points)
        self.questions = questions

    def get_question(
        self,
        exclude_hashes: set[str] = None,
        previous_answers: list[str] = None,
        exclude_external_ids: set[str] | None = None,
        target_date: date | None = None,
    ) -> Question | None:
        if not self.questions:
            logging.warning(f"StaticQuestionSource '{self.name}' has no questions.")
            return None

        available = self.questions
        if exclude_hashes:
            available = [q for q in self.questions if str(q.id) not in exclude_hashes]
            if not available:
                logging.warning(
                    f"Source '{self.name}' exhausted (all excluded). Using full pool."
                )
                available = self.questions

        question = random.choice(available)
        if self.default_points is not None:
            question.clue_value = self.default_points
        return question


class LazyFileQuestionSource(QuestionSource):
    """
    A source that loads questions from a file on demand and discards them after selection.

    Unlike StaticQuestionSource, this class stores only the loader callable and its
    arguments. The dataset is loaded each time get_question() is called, then
    immediately released, keeping memory usage low.
    """

    def __init__(
        self,
        name: str,
        weight: float,
        loader: Callable[..., list[Question]],
        loader_kwargs: dict = None,
        default_points: int | None = None,
    ):
        super().__init__(name, weight, default_points)
        self._loader = loader
        self._loader_kwargs = loader_kwargs or {}

    def get_question(
        self,
        exclude_hashes: set[str] = None,
        previous_answers: list[str] = None,
        exclude_external_ids: set[str] | None = None,
        target_date: date | None = None,
    ) -> Question | None:
        questions = self._loader(**self._loader_kwargs)

        if not questions:
            logging.warning(
                f"LazyFileQuestionSource '{self.name}' loaded no questions."
            )
            return None

        available = questions
        if exclude_hashes:
            available = [q for q in questions if str(q.id) not in exclude_hashes]
            if not available:
                logging.warning(
                    f"Source '{self.name}' exhausted (all excluded). Using full pool."
                )
                available = questions

        question = random.choice(available)
        if self.default_points is not None:
            question.clue_value = self.default_points
        return question


class GeminiQuestionSource(QuestionSource):
    """
    A source that generates questions using Gemini.
    """

    CATEGORIES = [
        "Nature",
        "Technology",
        "Home",
        "Food",
        "History",
        "Science",
        "Animals",
        "Geography",
        "Music",
        "Tools",
        "Space",
        "Literature",
        "Sports",
    ]

    def __init__(
        self,
        name: str,
        weight: float,
        gemini_manager,
        difficulty: str = "Medium",
        default_points: Optional[int] = None,
    ):
        super().__init__(name, weight, default_points)
        self.gemini_manager = gemini_manager
        self.difficulty = difficulty

    def get_question(
        self,
        exclude_hashes: set[str] = None,
        previous_answers: list[str] = None,
        exclude_external_ids: set[str] | None = None,
        target_date: date | None = None,
    ) -> Optional[Question]:
        if not self.gemini_manager:
            logging.error(f"GeminiQuestionSource '{self.name}' has no GeminiManager.")
            return None

        try:
            riddle_prompt_path = os.path.join(_PROJECT_ROOT, "prompts", "riddle.txt")
            with open(riddle_prompt_path, "r", encoding="utf-8") as f:
                prompt_template = f.read()
        except FileNotFoundError:
            logging.error("Riddle prompt file not found.")
            return None

        # Select a random category
        category = random.choice(self.CATEGORIES)

        # Build exclusions string
        exclusions_text = ""
        if previous_answers:
            exclusions_text = "Do not use any of the following answers: " + ", ".join(
                previous_answers
            )

        prompt = prompt_template.replace(
            '[Insert Your Desired Difficulty Here, e.g., "Medium"]', self.difficulty
        )
        prompt = prompt.replace("[Insert Category Here]", category)
        prompt = prompt.replace("[Insert Exclusions Here]", exclusions_text)

        # Default temperature for creativity
        generation_config = {"temperature": 1.0}

        response_text = self.gemini_manager.generate_content(
            prompt, generation_config=generation_config
        )

        if not response_text:
            logging.error("Failed to get response from Gemini.")
            return None

        # Parse the response
        try:
            lines = response_text.strip().split("\n")
            riddle_line = next(line for line in lines if line.startswith("Riddle:"))
            hint_line = next(line for line in lines if line.startswith("Hint:"))
            answer_line = next(line for line in lines if line.startswith("Answer:"))

            riddle = riddle_line.replace("Riddle:", "").strip()
            hint = hint_line.replace("Hint:", "").strip()
            answer = answer_line.replace("Answer:", "").strip()

            return Question(
                question=riddle,
                answer=answer,
                category=f"Riddle ({self.difficulty.lower()}) - {category}",
                hint=hint,
                data_source=f"gemini_{self.difficulty.lower()}",
                clue_value=self.default_points if self.default_points else 100,
            )
        except (StopIteration, IndexError) as e:
            logging.error(
                f"Failed to parse riddle from Gemini response: {e}\nResponse: {response_text}"
            )
            return None


DEFAULT_SUCCOTASH_POINTS_BY_TIER: dict[int, int] = {
    1: 100,
    2: 200,
    3: 200,
    4: 300,
    5: 300,
}


DEFAULT_NEWS_LOOKBACK_DAYS = 7
DEFAULT_NEWS_TOPIC_TEMPLATE = "{month} {year} current events"
_GENERIC_NEWS_CATEGORIES = frozenset({"news", "current events", "in the news"})


def resolve_news_topic(
    target_date: date,
    *,
    lookback_days: int = DEFAULT_NEWS_LOOKBACK_DAYS,
    topic_template: str = DEFAULT_NEWS_TOPIC_TEMPLATE,
) -> tuple[str, str]:
    """Return (succotash_topic, period_label) for a rolling monthly news query.

    When ``target_date.day <= lookback_days``, falls back to the previous month
    so early-month draws target a month with richer Wikipedia coverage.
    """
    ref_date = target_date
    if lookback_days > 0 and target_date.day <= lookback_days:
        ref_date = target_date.replace(day=1) - timedelta(days=1)

    month_name = ref_date.strftime("%B")
    year_str = str(ref_date.year)
    period_label = f"{month_name} {year_str}"
    topic = topic_template.format(
        month=month_name,
        year=year_str,
        period=period_label,
        date=target_date.isoformat(),
    )
    return topic, period_label


def _easiest_sort_key(raw_q) -> tuple[int, float]:
    tier = raw_q.difficulty_tier if raw_q.difficulty_tier is not None else 99
    score = raw_q.difficulty_score if raw_q.difficulty_score is not None else 999.0
    return (tier, score)


class SuccotashQuestionSource(QuestionSource):
    """A source that draws verified trivia questions from the Succotash API."""

    VALID_MODES = frozenset({"bank", "topic", "article", "featured_date", "news"})

    def __init__(
        self,
        name: str,
        weight: float,
        succotash_client,
        *,
        mode: str = "bank",
        difficulty: int | str | None = "easy",
        topic: str | None = None,
        article: str | None = None,
        featured_date: str | None = None,
        category: str | None = None,
        category_prefix: str | None = None,
        news_lookback_days: int = DEFAULT_NEWS_LOOKBACK_DAYS,
        news_topic_template: str = DEFAULT_NEWS_TOPIC_TEMPLATE,
        on_shortfall: str = "enqueue",
        proactive_topup: bool = True,
        poll_interval: float = 2.0,
        poll_timeout: float = 180.0,
        max_difficulty_tier: int | None = None,
        default_points: int | None = None,
        points_by_tier: dict[int, int] | None = None,
    ):
        super().__init__(name, weight, default_points)
        if mode not in self.VALID_MODES:
            raise ValueError(
                f"Unsupported Succotash mode '{mode}'. "
                f"Valid modes: {', '.join(sorted(self.VALID_MODES))}"
            )
        self.succotash_client = succotash_client
        self.mode = mode
        self.difficulty = difficulty
        self.topic = topic
        self.article = article
        self.featured_date = featured_date
        self.category = category
        self.category_prefix = category_prefix
        self.news_lookback_days = int(news_lookback_days)
        self.news_topic_template = news_topic_template
        self.on_shortfall = on_shortfall
        self.proactive_topup = proactive_topup
        self.poll_interval = poll_interval
        self.poll_timeout = poll_timeout
        self.max_difficulty_tier = max_difficulty_tier
        self.points_by_tier = (
            dict(points_by_tier) if points_by_tier is not None else None
        )

    def _resolve_points(self, difficulty_tier: int | None) -> int:
        if self.points_by_tier is not None:
            if difficulty_tier in self.points_by_tier:
                return self.points_by_tier[difficulty_tier]
            return self.default_points if self.default_points is not None else 100
        if self.default_points is not None:
            return self.default_points
        if difficulty_tier in DEFAULT_SUCCOTASH_POINTS_BY_TIER:
            return DEFAULT_SUCCOTASH_POINTS_BY_TIER[difficulty_tier]
        return 100

    def _selector_kwargs(
        self, target_date: date | None = None
    ) -> tuple[dict[str, str], str | None] | None:
        if self.mode == "bank":
            return {}, None
        if self.mode == "news":
            ref_date = target_date or date.today()
            news_topic, period_label = resolve_news_topic(
                ref_date,
                lookback_days=self.news_lookback_days,
                topic_template=self.news_topic_template,
            )
            return {"topic": news_topic}, period_label
        if self.mode == "topic":
            if not self.topic:
                logging.error(
                    "SuccotashQuestionSource '%s' requires 'topic' for mode='topic'.",
                    self.name,
                )
                return None
            return {"topic": self.topic}, None
        if self.mode == "article":
            if not self.article:
                logging.error(
                    "SuccotashQuestionSource '%s' requires 'article' for mode='article'.",
                    self.name,
                )
                return None
            return {"article": self.article}, None
        if not self.featured_date:
            logging.error(
                "SuccotashQuestionSource '%s' requires 'featured_date' for mode='featured_date'.",
                self.name,
            )
            return None
        return {"featured_date": self.featured_date}, None

    def to_question(
        self,
        raw_q,
        *,
        target: str | None = None,
        draw_source: str | None = None,
        period_label: str | None = None,
    ) -> Question:
        base_category = raw_q.category or raw_q.article_title or "General Knowledge"
        if self.mode == "news":
            prefix = self.category_prefix or "In the News"
            header = f"{prefix} ({period_label})" if period_label else prefix
            if (
                raw_q.category
                and raw_q.category.strip().lower() not in _GENERIC_NEWS_CATEGORIES
            ):
                category = f"{header} | {raw_q.category.strip()}"
            else:
                category = header
        elif self.category_prefix:
            category = f"{self.category_prefix} | {base_category}"
        else:
            category = base_category

        metadata = {
            "succotash_id": raw_q.id,
            "article_title": raw_q.article_title,
            "section_title": raw_q.section_title,
            "section_url": raw_q.section_url,
            "verbatim_quote": raw_q.verbatim_quote,
            "difficulty_tier": raw_q.difficulty_tier,
            "difficulty_score": raw_q.difficulty_score,
            "interestingness": raw_q.interestingness,
            "blind_solved": raw_q.blind_solved,
            "target": target,
            "draw_source": draw_source,
            "period_label": period_label,
        }
        metadata = {k: v for k, v in metadata.items() if v is not None}

        return Question(
            question=raw_q.question_text,
            answer=raw_q.answer,
            category=category,
            clue_value=self._resolve_points(raw_q.difficulty_tier),
            data_source=f"succotash:{self.name}",
            metadata=metadata,
            alternative_answers=list(raw_q.alternate_answers),
            external_id=raw_q.id or None,
        )

    def get_question(
        self,
        exclude_hashes: set[str] = None,
        previous_answers: list[str] = None,
        exclude_external_ids: set[str] | None = None,
        target_date: date | None = None,
    ) -> Optional[Question]:
        from src.core.succotash_client import SuccotashError

        if not self.succotash_client:
            logging.error(
                "SuccotashQuestionSource '%s' has no SuccotashClient.", self.name
            )
            return None

        resolved = self._selector_kwargs(target_date=target_date)
        if resolved is None:
            return None
        selector_kwargs, period_label = resolved

        exclude_ids = sorted(exclude_external_ids) if exclude_external_ids else []

        try:
            draw_result = self.succotash_client.draw_questions(
                **selector_kwargs,
                category=self.category,
                count=1,
                difficulty=self.difficulty,
                exclude_ids=exclude_ids,
                on_shortfall=self.on_shortfall,
                proactive_topup=self.proactive_topup,
            )
        except SuccotashError as exc:
            logging.warning("Succotash draw failed for source '%s': %s", self.name, exc)
            return None

        target = draw_result.target or selector_kwargs.get("topic")
        draw_source = draw_result.source
        difficulty_notice = draw_result.difficulty_notice
        candidates = draw_result.questions

        if draw_result.status == "generating" and draw_result.job_id:
            logging.info(
                "Succotash source '%s' queued generation job %s (%s). Polling...",
                self.name,
                draw_result.job_id,
                draw_result.step_label,
            )
            try:
                job = self.succotash_client.wait_for_job(
                    draw_result.job_id,
                    poll_interval=self.poll_interval,
                    timeout=self.poll_timeout,
                )
            except SuccotashError as exc:
                logging.warning(
                    "Succotash job %s failed for source '%s': %s",
                    draw_result.job_id,
                    self.name,
                    exc,
                )
                return None

            if job.status != "succeeded":
                logging.warning(
                    "Succotash job %s ended with status '%s': %s",
                    job.job_id,
                    job.status,
                    job.error_message,
                )
                return None

            candidates = job.questions
            difficulty_notice = job.difficulty_notice or difficulty_notice

        if difficulty_notice:
            logging.info(
                "Succotash source '%s' difficulty notice: %s",
                self.name,
                difficulty_notice,
            )

        for raw_q in sorted(candidates, key=_easiest_sort_key):
            if not raw_q.question_text or not raw_q.answer:
                logging.warning(
                    "Skipping incomplete Succotash question id=%s", raw_q.id
                )
                continue
            if (
                self.max_difficulty_tier is not None
                and raw_q.difficulty_tier is not None
                and raw_q.difficulty_tier > self.max_difficulty_tier
            ):
                logging.warning(
                    "Rejecting Succotash question id=%s (tier %s > max %s).",
                    raw_q.id,
                    raw_q.difficulty_tier,
                    self.max_difficulty_tier,
                )
                continue

            question = self.to_question(
                raw_q,
                target=target,
                draw_source=draw_source,
                period_label=period_label,
            )
            if exclude_hashes and str(question.id) in exclude_hashes:
                logging.info(
                    "Skipping Succotash question id=%s already present in local hashes.",
                    raw_q.id,
                )
                continue
            return question

        logging.warning(
            "Succotash source '%s' returned no eligible questions.", self.name
        )
        return None
