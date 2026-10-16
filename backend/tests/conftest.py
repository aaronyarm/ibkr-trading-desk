"""Every test run gets its own empty database, so no test reads or writes the live desk's data."""

import os
import tempfile
from pathlib import Path

os.environ["DESK_DB"] = str(Path(tempfile.mkdtemp(prefix="desk-test-")) / "desk.sqlite")
