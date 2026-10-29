"""Where the project's own files live: the web pages and the screenshot folder.

One place, so nothing else has to count parent directories to find the
repository root, which broke three times when the code moved under `src/`.
"""

from __future__ import annotations

from pathlib import Path

# src/agent/paths.py -> src/agent -> src -> the repository root
PROJECT_ROOT = Path(__file__).resolve().parents[2]

WEB = PROJECT_ROOT / "web"
ARTIFACTS = PROJECT_ROOT / ".civara"
