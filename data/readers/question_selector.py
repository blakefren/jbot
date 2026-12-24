from datetime import date
import random
from typing import Optional
from data.readers.question import Question
from data.readers.question_source import (
    QuestionSource,
    StaticQuestionSource,
    SuccotashQuestionSource,
)
import logging
import os
from src.core.gemini_manager import GeminiManager

# Project root for file paths
_PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


class QuestionSelector:
    """
    Manages the selection of trivia questions.
    Supports different modes for question selection.
    """

    def __init__(
        self,
        sources: list[QuestionSource] = None,
        questions: list[Question] = None,
        gemini_manager: GeminiManager | None = None,
        succotash_client=None,
        date_schedule=None,
        special_dates_enabled: bool = False,
    ):
        self.gemini_manager = gemini_manager
        self.succotash_client = succotash_client
        self.date_schedule = date_schedule
        self.special_dates_enabled = bool(special_dates_enabled)
        self.sources = sources or []

        # Legacy support: if questions are passed, treat as a default source
        if questions:
            self.sources.append(StaticQuestionSource("default", 100.0, questions))

        if not self.sources:
            logging.warning("QuestionSelector initialized with no sources.")

    def get_riddle_from_gemini(self, difficulty: str) -> Question | None:
        """
        Generates a riddle using the Gemini API and returns it as a Question object.
        """
        if not self.gemini_manager:
            raise ValueError("Gemini manager is not configured.")

        try:
            riddle_prompt_path = os.path.join(_PROJECT_ROOT, "prompts", "riddle.txt")
            with open(riddle_prompt_path, "r", encoding="utf-8") as f:
                prompt = f.read()
        except FileNotFoundError:
            logging.error("Riddle prompt file not found.")
            return None

        prompt = prompt.replace(
            '[Insert Your Desired Difficulty Here, e.g., "Medium"]', difficulty
        )
        # Defaults for direct calls
        prompt = prompt.replace("[Insert Category Here]", "General Knowledge")
        prompt = prompt.replace("[Insert Exclusions Here]", "")

        response_text = self.gemini_manager.generate_content(prompt)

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
                category=f"Riddle ({difficulty.lower()})",
                hint=hint,
                data_source="gemini",
            )
        except (StopIteration, IndexError) as e:
            logging.error(
                f"Failed to parse riddle from Gemini response: {e}\nResponse: {response_text}"
            )
            return None

    def get_hint_from_gemini(self, question: Question) -> Optional[str]:
        """
        Generates a hint for a given question using the Gemini API.
        """
        if not self.gemini_manager:
            raise ValueError("Gemini manager is not configured.")

        try:
            hint_prompt_path = os.path.join(_PROJECT_ROOT, "prompts", "hint.txt")
            with open(hint_prompt_path, "r", encoding="utf-8") as f:
                prompt = f.read()
        except FileNotFoundError:
            logging.error("Hint prompt file not found.")
            return None

        prompt = prompt.replace("[Insert your question here]", question.question)
        prompt = prompt.replace("[Insert your answer here]", question.answer)

        response_text = self.gemini_manager.generate_content(prompt)

        if not response_text:
            logging.error("Failed to get response from Gemini for hint.")
            return None

        # Parse the response
        try:
            lines = response_text.strip().split("\n")
            hint_line = next(line for line in lines if line.startswith("Hint:"))
            hint = hint_line.replace("Hint:", "").strip()
            return hint
        except StopIteration:
            logging.error(
                f"Failed to parse hint from Gemini response. Response: {response_text}"
            )
            return None

    def validate_question(self, question: Question) -> bool:
        """
        Uses Gemini to check if a question is valid (e.g. not broken or malformed).
        Returns True if valid, False if invalid.
        """
        if not self.gemini_manager:
            return True  # Assume valid if no LLM

        try:
            prompt_path = os.path.join(
                _PROJECT_ROOT, "prompts", "validate_question.txt"
            )
            with open(prompt_path, "r", encoding="utf-8") as f:
                prompt_template = f.read()
        except FileNotFoundError:
            logging.error("Validate question prompt file not found.")
            return True

        prompt = prompt_template.replace("[Insert Question Here]", question.question)
        prompt = prompt.replace("[Insert Answer Here]", question.answer)

        response = self.gemini_manager.generate_content(prompt)
        if not response:
            return True  # Fail open

        cleaned_response = response.strip().upper()
        # The prompt asks: "Is this question broken or invalid? Respond with only YES..."
        # So YES means it IS broken/invalid.
        if "YES" in cleaned_response:
            logging.info(f"Detected invalid question (by LLM): {question.question}")
            return False

        return True

    def _get_special_date_question(
        self,
        target_date: date | None,
        exclude_hashes: set[str] | None,
        previous_answers: list[str] | None,
        exclude_external_ids: set[str] | None,
    ) -> Question | None:
        if not (
            self.special_dates_enabled
            and self.date_schedule
            and self.succotash_client
            and target_date is not None
        ):
            return None

        special = self.date_schedule.match(target_date)
        if special is None:
            return None

        logging.info(
            "Matched special date '%s' for %s; drawing from Succotash.",
            special.name,
            target_date.isoformat(),
        )
        source = SuccotashQuestionSource(
            name=f"special_{special.slug}",
            weight=1.0,
            succotash_client=self.succotash_client,
            mode="article" if special.article else "topic",
            topic=special.topic,
            article=special.article,
            difficulty=special.difficulty,
            category_prefix=special.category,
        )
        try:
            question = source.get_question(
                exclude_hashes=exclude_hashes,
                previous_answers=previous_answers,
                exclude_external_ids=exclude_external_ids,
                target_date=target_date,
            )
        except Exception as exc:
            logging.error(
                "Special date source '%s' raised an error: %s", special.name, exc
            )
            return None

        if not question:
            logging.warning(
                "Special date '%s' returned no eligible question; falling back to weighted pool.",
                special.name,
            )
            return None

        question.metadata["special_date"] = special.name
        question.is_valid = bool(self.validate_question(question))
        return question

    def get_random_question(
        self,
        exclude_hashes: set[str] = None,
        previous_answers: list[str] = None,
        exclude_external_ids: set[str] | None = None,
        target_date: date | None = None,
    ) -> Question:
        """
        Returns a question, checking special-date overrides first when enabled,
        then falling back to weighted random selection across positive-weight sources.

        If a chosen source fails or returns no question, falls back to remaining
        eligible sources without replacement before returning None.

        Args:
            exclude_hashes: Set of question hashes (as strings) to exclude from selection.
            previous_answers: List of recent answers to avoid duplicating (for generative sources).
            exclude_external_ids: Set of external source IDs (e.g. Succotash UUIDs) to exclude.
            target_date: Optional calendar date (in bot timezone) for date-aware sources.

        Returns:
            A selected Question, or None if no questions are available.
        """
        logging.debug("QuestionSelector.get_random_question")

        special_question = self._get_special_date_question(
            target_date=target_date,
            exclude_hashes=exclude_hashes,
            previous_answers=previous_answers,
            exclude_external_ids=exclude_external_ids,
        )
        if special_question is not None:
            return special_question

        if not self.sources:
            return None

        remaining = [s for s in self.sources if s.weight > 0]
        if not remaining:
            logging.warning("No question sources with positive weight available.")
            return None

        while remaining:
            total_weight = sum(s.weight for s in remaining)
            pick = random.uniform(0, total_weight)
            current = 0.0
            chosen_index = len(remaining) - 1
            for index, candidate in enumerate(remaining):
                current += candidate.weight
                if pick <= current:
                    chosen_index = index
                    break

            source = remaining.pop(chosen_index)
            logging.info(f"Selected question source: {source.name}")
            try:
                question = source.get_question(
                    exclude_hashes=exclude_hashes,
                    previous_answers=previous_answers,
                    exclude_external_ids=exclude_external_ids,
                    target_date=target_date,
                )
            except Exception as exc:
                logging.error(
                    f"Source {source.name} raised an error while fetching a question: {exc}"
                )
                continue

            if not question:
                logging.warning(f"Source {source.name} returned no question.")
                continue

            # Validate it
            if self.validate_question(question):
                question.is_valid = True
            else:
                question.is_valid = False

            return question

        logging.warning("All eligible question sources returned no question.")
        return None
