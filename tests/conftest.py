import sys
from pathlib import Path

# Import the app package from the repository root when running plain `pytest`
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
