import os

# Tests that fall back to ConfigReader() without a local .env (e.g. in CI) need a
# non-placeholder token so validate_config() does not reject .env.template's marker.
# Config validation tests clear os.environ explicitly to test placeholder rejection.
os.environ.setdefault("JBOT_DISCORD_BOT_TOKEN", "test-discord-token")
