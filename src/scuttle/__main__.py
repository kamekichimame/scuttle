"""Run scuttle as `python3 -m scuttle` or as a script path.

The agent starts `scuttle fire` as `python3 -I <this file>`. Isolated mode does
not put the script's directory on sys.path, so the package's parent directory is
added here.
"""

import os
import sys

if not __package__:
    sys.dont_write_bytecode = True
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from scuttle.cli import main  # noqa: E402

sys.exit(main())
