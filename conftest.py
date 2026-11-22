"""Suite-wide path setup: `import atlas.<mod>` resolves to the package in atlas/atlas/."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "atlas"))
