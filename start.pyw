"""Double-clicking the desktop shortcut runs this."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from voiceapp.launcher import main

if __name__ == "__main__":
    main()
