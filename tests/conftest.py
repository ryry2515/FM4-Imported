"""Put builder/ on the import path: its modules import each other by plain name (import stfs, import lsb2, ...)."""
import sys
from pathlib import Path

BUILDER = Path(__file__).resolve().parents[1] / "builder"
if str(BUILDER) not in sys.path:
    sys.path.insert(0, str(BUILDER))
