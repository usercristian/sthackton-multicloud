import os
import sys

# Makes app.py and telemetry.py importable whether pytest runs from the
# service directory (CI) or from the repository root.
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
