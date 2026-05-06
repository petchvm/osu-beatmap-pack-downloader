"""Bootstrap entry point for PyInstaller. Importing the real `app` module via
its package path is what lets the relative imports inside it resolve correctly
in frozen mode (PyInstaller would otherwise run app.py as bare __main__).
"""
import sys
from osu_beatmap_pack_downloader.app import main

if __name__ == "__main__":
    sys.exit(main())
