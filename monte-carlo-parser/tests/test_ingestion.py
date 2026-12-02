"""Unit tests for ELT ingestion extractors and loaders."""
import os
import sys

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from tests.unit.test_extract import *  # noqa: F401,F403
from tests.unit.test_load import *  # noqa: F401,F403
