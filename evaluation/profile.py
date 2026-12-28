"""Generate a test profile for evaluation.delivery. Never load it into the normal app."""
from pathlib import Path
import sys

from deploy.trial.prepare import create, credentials, render_env


def generate(path):
    compose, app = credentials()
    sql = app["IA_DATABASE_URL"]
    base, query = sql.split("?", 1)
    values = {
        **compose, **app,
        "IA_PLATFORM": "1", "IA_PROVIDER": "private", "IA_MODE": "pi",
        "IA_TEST_DATABASE_URL": base + "_test?" + query,
    }
    create(path, render_env(values))


if __name__ == "__main__":
    generate(Path(sys.argv[1] if len(sys.argv) == 2 else ".env.trial"))
