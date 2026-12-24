import os
from dotenv import load_dotenv
import logging
import tomllib

# Define the paths for the .env files
BASE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
ENV_PATH = os.path.join(BASE_DIR, ".env")
ENV_TEMPLATE_PATH = os.path.join(BASE_DIR, ".env.template")
SOURCES_TOML_PATH = os.path.join(BASE_DIR, "sources.toml")
SPECIAL_DATES_TOML_PATH = os.path.join(BASE_DIR, "special_dates.toml")

REQUIRED_PLACEHOLDER = "__REQUIRED__"
OPTIONAL_PLACEHOLDER = "__OPTIONAL__"


def load_config():
    """
    Load configuration from .env (overrides/secrets) and .env.template (defaults).

    Precedence (highest to lowest):
    1. Existing process environment variables (e.g. Railway / shell)
    2. Local .env file (optional overrides and secrets)
    3. .env.template (version-controlled defaults)
    """
    if os.path.exists(ENV_PATH):
        load_dotenv(dotenv_path=ENV_PATH, override=False)
    if os.path.exists(ENV_TEMPLATE_PATH):
        load_dotenv(dotenv_path=ENV_TEMPLATE_PATH, override=False)


class MissingConfigurationError(Exception):
    """Raised when a required configuration key is missing."""

    pass


class ConfigReader:
    """
    A class to read configuration from environment variables.
    """

    def __init__(self):
        """
        Loads configuration from environment variables and TOML sources.
        """
        load_config()
        self.validate_config()
        self._toml_config = self._load_toml_config()

    def validate_config(self):
        """
        Validates that all keys in .env.template exist in the current configuration.
        """
        if not os.path.exists(ENV_TEMPLATE_PATH):
            logging.warning(
                f"Template file not found at {ENV_TEMPLATE_PATH}, skipping validation."
            )
            return

        missing_keys = []
        placeholder_keys = []
        with open(ENV_TEMPLATE_PATH, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue

                # key=value
                if "=" in line:
                    key = line.split("=", 1)[0].strip()
                    if key not in os.environ:
                        missing_keys.append(key)
                    else:
                        val = os.environ.get(key, "").strip()
                        if val == REQUIRED_PLACEHOLDER:
                            placeholder_keys.append(key)
                        elif val == OPTIONAL_PLACEHOLDER:
                            logging.warning(
                                f"Configuration key '{key}' is still set to template "
                                f"placeholder '{OPTIONAL_PLACEHOLDER}'; feature will be disabled."
                            )

        if missing_keys or placeholder_keys:
            problems = []
            if missing_keys:
                problems.append(
                    f"Missing {len(missing_keys)} critical configuration keys: {', '.join(missing_keys)}"
                )
            if placeholder_keys:
                problems.append(
                    f"Unconfigured placeholder values for {len(placeholder_keys)} required keys: {', '.join(placeholder_keys)}"
                )
            raise MissingConfigurationError(
                "\n".join(problems)
                + "\nPlease set real values in your .env file or environment variables."
            )

    def get(self, key: str, default=None):
        """
        Retrieves a configuration value by key from environment variables.

        Args:
            key (str): The key to look for in the environment variables.
            default: The default value to return if the key is not found.
                     DEPRECATED: Supply defaults in .env.template instead.

        Returns:
            The value associated with the key.

        Raises:
            MissingConfigurationError: If the key is not found and no default is provided.
        """
        value = os.environ.get(key)

        if value is None:
            if default is not None:
                return default
            raise MissingConfigurationError(
                f"Configuration key '{key}' is missing from environment."
            )

        return value

    def get_bool(self, key: str) -> bool:
        """
        Retrieves a boolean configuration value by key.

        Args:
            key (str): The key to look for in the configuration.

        Returns:
            bool: The boolean value associated with the key.
        """
        value = self.get(key)
        return value.lower() in ("true", "1", "t", "y", "yes")

    def get_gemini_api_key(self) -> str:
        """
        Retrieves the Gemini API key from environment variables.

        Returns:
            str: The Gemini API key.
        """
        key = self.get("GEMINI_API_KEY")
        if not key or key.strip() == OPTIONAL_PLACEHOLDER:
            raise ValueError("GEMINI_API_KEY not found in environment variables.")
        return key

    def get_succotash_api_key(self) -> str:
        """
        Retrieves the Succotash API key from environment variables.

        Returns:
            str: The Succotash API key.
        """
        key = self.get("SUCCOTASH_API_KEY")
        if not key or key.strip() == OPTIONAL_PLACEHOLDER:
            raise ValueError("SUCCOTASH_API_KEY not found in environment variables.")
        return key.strip()

    def get_succotash_api_url(self) -> str:
        """Retrieves the Succotash API base URL from environment variables."""
        from src.core.succotash_client import DEFAULT_SUCCOTASH_URL

        url = self.get("SUCCOTASH_API_URL", DEFAULT_SUCCOTASH_URL)
        return url.strip() if url and url.strip() else DEFAULT_SUCCOTASH_URL

    def is_seasons_enabled(self) -> bool:
        """Check if seasons feature is enabled."""
        return self.get_bool("JBOT_ENABLE_SEASONS")

    def is_special_dates_enabled(self) -> bool:
        """Check if holiday / special-date trivia overrides are enabled."""
        return self.get_bool("JBOT_ENABLE_SPECIAL_DATES")

    def load_date_schedule(self):
        """Load special-date trivia rules from special_dates.toml."""
        from src.core.date_schedule import DateSchedule

        if not os.path.exists(SPECIAL_DATES_TOML_PATH):
            logging.warning(
                f"Special dates config not found at {SPECIAL_DATES_TOML_PATH}; "
                "no special dates loaded."
            )
            return DateSchedule([])
        try:
            return DateSchedule.from_toml(SPECIAL_DATES_TOML_PATH)
        except tomllib.TOMLDecodeError as e:
            raise ValueError(
                f"Malformed TOML configuration in {SPECIAL_DATES_TOML_PATH}:\n{e}\n"
                f"Please fix the syntax errors in the configuration file."
            )

    def get_season_mode(self) -> str:
        """Get season mode: 'calendar' or 'rolling'."""
        return self.get("JBOT_SEASON_MODE", "calendar")

    def get_season_duration_days(self) -> int:
        """Get season duration in days (only used for rolling mode)."""
        return int(self.get("JBOT_SEASON_DURATION_DAYS"))

    def get_season_auto_create(self) -> bool:
        """Check if seasons should be auto-created."""
        return self.get_bool("JBOT_SEASON_AUTO_CREATE")

    def get_season_trophy_positions(self) -> int:
        """Get number of trophy positions (typically 3 for gold/silver/bronze)."""
        return int(self.get("JBOT_SEASON_TROPHY_POSITIONS"))

    def get_season_announce_end(self) -> bool:
        """Check if season end should be announced."""
        return self.get_bool("JBOT_SEASON_ANNOUNCE_END")

    def get_season_announce_start(self) -> bool:
        """Check if season start should be announced."""
        return self.get_bool("JBOT_SEASON_ANNOUNCE_START")

    def get_season_reminder_days(self) -> int:
        """Get number of days before season end to send reminder."""
        return int(self.get("JBOT_SEASON_REMINDER_DAYS"))

    def _load_toml_config(self) -> dict:
        """
        Loads the TOML configuration file.
        Crashes gracefully with a clear error message if the file is missing or malformed.
        """
        if not os.path.exists(SOURCES_TOML_PATH):
            raise FileNotFoundError(
                f"Required configuration file not found: {SOURCES_TOML_PATH}\n"
                f"This file is required to start the bot. Please ensure it exists."
            )

        try:
            with open(SOURCES_TOML_PATH, "rb") as f:
                return tomllib.load(f)
        except tomllib.TOMLDecodeError as e:
            raise ValueError(
                f"Malformed TOML configuration in {SOURCES_TOML_PATH}:\n{e}\n"
                f"Please fix the syntax errors in the configuration file."
            )
        except Exception as e:
            raise RuntimeError(
                f"Failed to load TOML configuration from {SOURCES_TOML_PATH}: {e}"
            )

    def get_dataset_path(self, dataset_name: str) -> str:
        """
        Retrieves the file path for a dataset from the TOML configuration.

        Args:
            dataset_name: The key name of the dataset in [datasets] section.

        Returns:
            The absolute path to the dataset file.

        Raises:
            KeyError: If the dataset name is not found in the configuration.
        """
        datasets = self._toml_config.get("datasets", {})
        if dataset_name not in datasets:
            raise KeyError(
                f"Dataset '{dataset_name}' not found in {SOURCES_TOML_PATH}.\n"
                f"Available datasets: {', '.join(datasets.keys())}"
            )

        relative_path = datasets[dataset_name]
        datasets_dir = os.environ.get("JBOT_DATASETS_DIR", BASE_DIR)
        return os.path.join(datasets_dir, relative_path)

    def parse_question_sources(self, gemini_manager=None, succotash_client=None):
        """
        Parses question sources from the TOML configuration and returns QuestionSource objects.
        Raises RuntimeError if no valid sources are found.

        File-based sources are wrapped in LazyFileQuestionSource so that dataset files
        are loaded on demand (at question-selection time) rather than held in memory.
        """
        from data.readers.question_source import (
            GeminiQuestionSource,
            LazyFileQuestionSource,
            SuccotashQuestionSource,
        )
        from data.readers.tsv import read_jeopardy_questions
        from data.readers.csv_reader import (
            read_knowledge_bowl_questions,
            read_simple_questions,
        )

        sources = []
        source_configs = self._toml_config.get("source", [])

        if not source_configs:
            raise RuntimeError(
                f"No question sources defined in {SOURCES_TOML_PATH}.\n"
                f"At least one [[source]] must be configured for the bot to start."
            )

        for source_config in source_configs:
            s_name = source_config.get("name")
            s_type = source_config.get("type")
            s_weight = source_config.get("weight", 1.0)

            if not s_name or not s_type:
                logging.warning(
                    f"Invalid source config, missing name or type: {source_config}"
                )
                continue

            default_points = source_config.get("points")

            if s_type == "gemini":
                if not gemini_manager:
                    logging.warning(
                        f"Skipping Gemini source {s_name} because GeminiManager is not available."
                    )
                    continue

                difficulty = source_config.get("difficulty", "Medium")
                sources.append(
                    GeminiQuestionSource(
                        s_name, s_weight, gemini_manager, difficulty, default_points
                    )
                )
                logging.info(
                    f"Added Gemini source: {s_name} (weight={s_weight}, difficulty={difficulty}, points={default_points})"
                )

            elif s_type == "file":
                dataset_name = source_config.get("dataset")
                if not dataset_name:
                    logging.warning(f"File source {s_name} missing 'dataset' reference")
                    continue

                try:
                    dataset_path = self.get_dataset_path(dataset_name)
                except KeyError as e:
                    logging.error(f"Failed to load file source {s_name}: {e}")
                    continue

                if not os.path.isfile(dataset_path):
                    logging.warning(
                        f"Skipping file source {s_name}: dataset file not found at {dataset_path}"
                    )
                    continue

                reader_type = source_config.get("reader", "")

                # Build a lazy loader so datasets are loaded on demand and not held in memory.
                if reader_type == "jeopardy":
                    difficulty = source_config.get("difficulty", "easy")
                    final_jeopardy_score = default_points if default_points else 300
                    loader = read_jeopardy_questions
                    loader_kwargs = {
                        "file_path": dataset_path,
                        "difficulty": difficulty,
                        "final_jeopardy_score": final_jeopardy_score,
                    }
                elif reader_type == "knowledge_bowl":
                    loader = read_knowledge_bowl_questions
                    loader_kwargs = {"file_path": dataset_path}
                elif reader_type == "simple":
                    category = source_config.get("category", dataset_name)
                    loader = read_simple_questions
                    loader_kwargs = {"file_path": dataset_path, "source": category}
                else:
                    logging.error(
                        f"File source {s_name} has unknown reader type: {reader_type}"
                    )
                    continue

                sources.append(
                    LazyFileQuestionSource(
                        s_name, s_weight, loader, loader_kwargs, default_points
                    )
                )
                logging.info(
                    f"Added file source: {s_name} (weight={s_weight}, reader={reader_type})"
                )

            elif s_type == "succotash":
                if not succotash_client:
                    logging.warning(
                        f"Skipping Succotash source {s_name} because SuccotashClient is not available."
                    )
                    continue

                raw_tier_points = source_config.get("points_by_tier")
                points_by_tier = None
                if isinstance(raw_tier_points, dict):
                    try:
                        points_by_tier = {
                            int(tier): int(pts) for tier, pts in raw_tier_points.items()
                        }
                    except (TypeError, ValueError) as exc:
                        logging.error(
                            f"Invalid points_by_tier for Succotash source {s_name}: {exc}"
                        )
                        continue

                try:
                    succotash_source = SuccotashQuestionSource(
                        s_name,
                        s_weight,
                        succotash_client,
                        mode=source_config.get("mode", "bank"),
                        difficulty=source_config.get("difficulty", "easy"),
                        topic=source_config.get("topic"),
                        article=source_config.get("article"),
                        featured_date=source_config.get("featured_date"),
                        category=source_config.get("category"),
                        category_prefix=source_config.get("category_prefix"),
                        news_lookback_days=int(
                            source_config.get("news_lookback_days", 7)
                        ),
                        news_topic_template=source_config.get(
                            "news_topic_template", "{month} {year} current events"
                        ),
                        on_shortfall=source_config.get("on_shortfall", "enqueue"),
                        proactive_topup=bool(
                            source_config.get("proactive_topup", True)
                        ),
                        poll_timeout=float(source_config.get("poll_timeout", 180.0)),
                        max_difficulty_tier=source_config.get("max_difficulty_tier"),
                        default_points=default_points,
                        points_by_tier=points_by_tier,
                    )
                except ValueError as exc:
                    logging.error(
                        f"Failed to configure Succotash source {s_name}: {exc}"
                    )
                    continue

                sources.append(succotash_source)
                logging.info(
                    f"Added Succotash source: {s_name} "
                    f"(weight={s_weight}, mode={succotash_source.mode}, difficulty={succotash_source.difficulty})"
                )

        if not sources:
            logging.warning(
                f"No valid question sources loaded from {SOURCES_TOML_PATH}. "
                f"The bot will start but cannot serve questions until datasets are available."
            )

        return sources
