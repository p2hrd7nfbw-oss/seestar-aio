"""Used by setup.bat: exits with 0 if this Python can run the app (64-bit, 3.11 or newer), otherwise with 1."""
import sys

sys.exit(0 if sys.version_info[:2] >= (3, 11) and sys.maxsize > 2 ** 32 else 1)
