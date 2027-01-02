"""Run this checkout using the existing next_gen credentials without copying them."""
from dataclasses import replace
import os
from pathlib import Path
import sys

from dotenv import load_dotenv

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))

import main as app

if __name__ == "__main__":
    environment = dict(os.environ)
    environment.pop("CLIPAI_SHARED_ROOT", None)
    paths = app.build_application_paths(root, environment)

    def load_candidate_secrets(path, *, override):
        result = load_dotenv(path, override=override)
        os.environ.pop("CLIPAI_TEST_UNDO_EDITOR_PID", None)
        return result

    app.load_dotenv = load_candidate_secrets
    app._run_application(replace(paths, secrets_file=root.parent / "next_gen" / ".env"))
