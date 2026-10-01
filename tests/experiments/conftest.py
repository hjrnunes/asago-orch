import sys
from pathlib import Path

_EXPERIMENTS = Path(__file__).resolve().parents[2] / "scripts" / "experiments"
if str(_EXPERIMENTS) not in sys.path:
    sys.path.insert(0, str(_EXPERIMENTS))
