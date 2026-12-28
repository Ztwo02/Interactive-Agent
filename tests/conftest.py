"""Use only deliberate process-level test settings, never a developer's application .env."""
import os

# Settings.read() in a test must not load deployment endpoints or credentials, even
# when the whole suite runs beside a local .env on a developer workstation.
os.environ["PYTHON_DOTENV_DISABLED"] = "1"
_keep = {"IA_PI_BIN", "IA_PI_TESTS", "IA_TEST_DATABASE_URL", "IA_RACE_ROUNDS",
         "IA_TRIAL_CLUSTER_CONFIRM"}
if os.getenv("IA_TRIAL_CLUSTER_CONFIRM") == "ia-trial-order/order-api":
    _keep.update({"IA_TARGETS_FILE", "IA_EXECUTOR_TARGETS_FILE"})
for name in list(os.environ):
    if ((name.startswith("IA_") and name not in _keep)
            or name in {"DASHSCOPE_API_KEY", "DEEPSEEK_API_KEY"}):
        os.environ.pop(name, None)
