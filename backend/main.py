"""Vercel entrypoint: exposes the FastAPI app from the src/ layout. Local and Docker runs use twiggy-serve."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "src"))

from twiggy.main import app

__all__ = ["app"]
