"""Test package. Seeds the env vars app.config requires before any app import."""
import os
import sys
from pathlib import Path

# Make the app package and its bundled dependencies importable no matter which
# directory the test runner is started from.
ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT / ".deps", ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

os.environ.setdefault("BOT_TOKEN", "123456:TESTTOKEN")
os.environ.setdefault("DATABASE_URL", "postgresql://betting:betting@localhost:5432/betting")
