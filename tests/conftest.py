import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
# Development-only convenience. The distributed application has no dependency on its parent project.
parent_browsers = ROOT.parent / 'data' / 'browsers'
if parent_browsers.is_dir():
    os.environ.setdefault('PLAYWRIGHT_BROWSERS_PATH', str(parent_browsers))
