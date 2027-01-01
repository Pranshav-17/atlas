import os
import sys
import tempfile

__version__ = "1.1.1"  # the same as in pyproject.toml


def main() -> None:
    if "--selftest" in sys.argv:  # before importing the app, which starts the mic, voice and GPU
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as own:
            os.environ["ATLAS_HOME"] = own  # never the user's notes, chat or settings
            from atlas import selftest

            selftest.run()
        return
    from atlas.app import main as run

    run()
