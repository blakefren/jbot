import unittest
import os
import tempfile
from unittest.mock import patch, call
from src.cfg.main import (
    ConfigReader,
    load_config,
    MissingConfigurationError,
    ENV_PATH,
    ENV_TEMPLATE_PATH,
    REQUIRED_PLACEHOLDER,
    OPTIONAL_PLACEHOLDER,
)


class TestConfigReader(unittest.TestCase):
    @patch("src.cfg.main.load_dotenv")
    @patch("os.path.exists")
    def test_load_config_loads_env_then_template(self, mock_exists, mock_load_dotenv):
        """Test that .env is loaded before .env.template so overrides take precedence."""
        mock_exists.return_value = True
        load_config()
        self.assertEqual(
            mock_load_dotenv.call_args_list,
            [
                call(dotenv_path=ENV_PATH, override=False),
                call(dotenv_path=ENV_TEMPLATE_PATH, override=False),
            ],
        )

    @patch("src.cfg.main.load_dotenv")
    @patch("os.path.exists")
    def test_load_config_without_env_uses_template(self, mock_exists, mock_load_dotenv):
        """Test that missing .env falls back to .env.template without copying."""
        mock_exists.side_effect = lambda p: p == ENV_TEMPLATE_PATH
        load_config()
        mock_load_dotenv.assert_called_once_with(
            dotenv_path=ENV_TEMPLATE_PATH, override=False
        )

    def test_load_config_precedence(self):
        """Test process env > .env (including empty overrides) > .env.template."""
        with tempfile.TemporaryDirectory() as tmpdir:
            env_file = os.path.join(tmpdir, ".env")
            template_file = os.path.join(tmpdir, ".env.template")
            with open(env_file, "w", encoding="utf-8") as f:
                f.write("TEST_OVERRIDE=from_env\nTEST_EMPTY=\n")
            with open(template_file, "w", encoding="utf-8") as f:
                f.write(
                    "TEST_PROC=from_template\n"
                    "TEST_OVERRIDE=from_template\n"
                    "TEST_EMPTY=from_template\n"
                    "TEST_DEFAULT=from_template\n"
                )

            with (
                patch("src.cfg.main.ENV_PATH", env_file),
                patch("src.cfg.main.ENV_TEMPLATE_PATH", template_file),
                patch.dict(os.environ, {"TEST_PROC": "from_process"}, clear=True),
            ):
                load_config()
                self.assertEqual(os.environ["TEST_PROC"], "from_process")
                self.assertEqual(os.environ["TEST_OVERRIDE"], "from_env")
                self.assertEqual(os.environ["TEST_EMPTY"], "")
                self.assertEqual(os.environ["TEST_DEFAULT"], "from_template")

    @patch("src.cfg.main.ConfigReader.validate_config")
    @patch.dict(os.environ, {"JBOT_KEY1": "value1"})
    def test_get_existing_key(self, mock_validate):
        """Test getting an existing key."""
        config_reader = ConfigReader()
        self.assertEqual(config_reader.get("JBOT_KEY1"), "value1")

    @patch("src.cfg.main.ConfigReader.validate_config")
    def test_get_non_existing_key(self, mock_validate):
        """Test getting a non-existing key raises MissingConfigurationError."""
        config_reader = ConfigReader()
        with self.assertRaises(MissingConfigurationError):
            config_reader.get("JBOT_NON_EXISTENT_KEY")

    @patch("src.cfg.main.ConfigReader.validate_config")
    def test_get_non_existing_key_with_default(self, mock_validate):
        """Test getting a non-existing key with a default value."""
        config_reader = ConfigReader()
        self.assertEqual(
            config_reader.get("JBOT_NON_EXISTENT_KEY", "default_val"), "default_val"
        )

    @patch("src.cfg.main.ConfigReader.validate_config")
    @patch.dict(
        os.environ,
        {
            "JBOT_TRUE_VAL": "true",
            "JBOT_ONE_VAL": "1",
            "JBOT_T_VAL": "t",
            "JBOT_Y_VAL": "y",
            "JBOT_YES_VAL": "yes",
            "JBOT_MIXED_CASE": "True",
        },
    )
    def test_get_bool_true(self, mock_validate):
        """Test getting various 'true' boolean values."""
        config_reader = ConfigReader()
        self.assertTrue(config_reader.get_bool("JBOT_TRUE_VAL"))
        self.assertTrue(config_reader.get_bool("JBOT_ONE_VAL"))
        self.assertTrue(config_reader.get_bool("JBOT_T_VAL"))
        self.assertTrue(config_reader.get_bool("JBOT_Y_VAL"))
        self.assertTrue(config_reader.get_bool("JBOT_YES_VAL"))
        self.assertTrue(config_reader.get_bool("JBOT_MIXED_CASE"))

    @patch("src.cfg.main.ConfigReader.validate_config")
    @patch.dict(
        os.environ,
        {"JBOT_FALSE_VAL": "false", "JBOT_OTHER_VAL": "any other value"},
    )
    def test_get_bool_false(self, mock_validate):
        """Test getting 'false' boolean values."""
        config_reader = ConfigReader()
        self.assertFalse(config_reader.get_bool("JBOT_FALSE_VAL"))
        self.assertFalse(config_reader.get_bool("JBOT_OTHER_VAL"))

    @patch("src.cfg.main.ConfigReader.validate_config")
    def test_get_bool_non_existing(self, mock_validate):
        """Test getting a boolean for a non-existing key."""
        config_reader = ConfigReader()
        with self.assertRaises(MissingConfigurationError):
            config_reader.get_bool("JBOT_NON_EXISTENT_KEY")

    @patch("src.cfg.main.ConfigReader.validate_config")
    @patch.dict(os.environ, {"GEMINI_API_KEY": "test_api_key_12345"})
    def test_get_gemini_api_key_success(self, mock_validate):
        """Test successfully retrieving the Gemini API key."""
        config_reader = ConfigReader()
        self.assertEqual(config_reader.get_gemini_api_key(), "test_api_key_12345")

    @patch("src.cfg.main.ConfigReader.validate_config")
    def test_get_gemini_api_key_not_found(self, mock_validate):
        """Test that MissingConfigurationError is raised when GEMINI_API_KEY is not set."""
        config_reader = ConfigReader()
        # Ensure the key is not in the environment
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(MissingConfigurationError) as context:
                config_reader.get_gemini_api_key()
            self.assertIn("GEMINI_API_KEY", str(context.exception))

    def test_validate_config_rejects_required_placeholder(self):
        """Startup fails if a __REQUIRED__ template placeholder is not overridden."""
        with tempfile.TemporaryDirectory() as tmpdir:
            template_file = os.path.join(tmpdir, ".env.template")
            with open(template_file, "w", encoding="utf-8") as f:
                f.write(
                    f"JBOT_DISCORD_BOT_TOKEN={REQUIRED_PLACEHOLDER}\n"
                    f"GEMINI_API_KEY={OPTIONAL_PLACEHOLDER}\n"
                )
            with (
                patch("src.cfg.main.ENV_PATH", os.path.join(tmpdir, ".env")),
                patch("src.cfg.main.ENV_TEMPLATE_PATH", template_file),
                patch.dict(os.environ, {}, clear=True),
            ):
                with self.assertRaises(MissingConfigurationError) as ctx:
                    ConfigReader()
                self.assertIn("JBOT_DISCORD_BOT_TOKEN", str(ctx.exception))

    def test_validate_config_warns_on_optional_placeholder_and_disables_gemini(self):
        """An __OPTIONAL__ GEMINI_API_KEY warns without failing startup and disables Gemini."""
        with tempfile.TemporaryDirectory() as tmpdir:
            template_file = os.path.join(tmpdir, ".env.template")
            with open(template_file, "w", encoding="utf-8") as f:
                f.write(
                    f"JBOT_DISCORD_BOT_TOKEN={REQUIRED_PLACEHOLDER}\n"
                    f"GEMINI_API_KEY={OPTIONAL_PLACEHOLDER}\n"
                )
            with (
                patch("src.cfg.main.ENV_PATH", os.path.join(tmpdir, ".env")),
                patch("src.cfg.main.ENV_TEMPLATE_PATH", template_file),
                patch.dict(
                    os.environ,
                    {"JBOT_DISCORD_BOT_TOKEN": "real-discord-token"},
                    clear=True,
                ),
                self.assertLogs(level="WARNING") as logs,
            ):
                reader = ConfigReader()
                self.assertTrue(any("GEMINI_API_KEY" in m for m in logs.output))
                with self.assertRaises(ValueError):
                    reader.get_gemini_api_key()

    @patch("src.cfg.main.ConfigReader.validate_config")
    @patch.dict(
        os.environ,
        {
            "SUCCOTASH_API_KEY": "  succ-key-123  ",
            "SUCCOTASH_API_URL": " https://custom.succotash.test ",
        },
    )
    def test_get_succotash_config_success(self, mock_validate):
        config_reader = ConfigReader()
        self.assertEqual(config_reader.get_succotash_api_key(), "succ-key-123")
        self.assertEqual(
            config_reader.get_succotash_api_url(), "https://custom.succotash.test"
        )

    @patch("src.cfg.main.ConfigReader.validate_config")
    def test_get_succotash_config_missing_and_optional(self, mock_validate):
        config_reader = ConfigReader()
        with patch.dict(
            os.environ, {"SUCCOTASH_API_KEY": OPTIONAL_PLACEHOLDER}, clear=True
        ):
            with self.assertRaises(ValueError):
                config_reader.get_succotash_api_key()
            self.assertEqual(
                config_reader.get_succotash_api_url(),
                "https://succotash-production.up.railway.app",
            )
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(MissingConfigurationError):
                config_reader.get_succotash_api_key()

    @patch("src.cfg.main.ConfigReader.validate_config")
    def test_special_dates_enabled_and_schedule_loading(self, mock_validate):
        with patch.dict(os.environ, {"JBOT_ENABLE_SPECIAL_DATES": "True"}):
            reader = ConfigReader()
            self.assertTrue(reader.is_special_dates_enabled())
        with patch.dict(os.environ, {"JBOT_ENABLE_SPECIAL_DATES": "False"}):
            reader = ConfigReader()
            self.assertFalse(reader.is_special_dates_enabled())

        # Missing special_dates.toml returns an empty schedule safely.
        with patch("src.cfg.main.SPECIAL_DATES_TOML_PATH", "/nonexistent/dates.toml"):
            schedule = reader.load_date_schedule()
            self.assertEqual(schedule.entries, [])

        # Malformed special_dates.toml raises ValueError.
        with tempfile.TemporaryDirectory() as tmpdir:
            bad_path = os.path.join(tmpdir, "bad_dates.toml")
            with open(bad_path, "w", encoding="utf-8") as f:
                f.write("[special_date\n")
            with patch("src.cfg.main.SPECIAL_DATES_TOML_PATH", bad_path):
                with self.assertRaises(ValueError):
                    reader.load_date_schedule()

    # NOTE: parse_question_sources tests have been moved to test_toml_config.py
    # The old JBOT_EXTRA_SOURCES parsing has been deprecated in favor of TOML configuration


if __name__ == "__main__":
    unittest.main()
