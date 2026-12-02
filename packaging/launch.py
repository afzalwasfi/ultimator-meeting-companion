"""Entry point for the packaged (installed) app. Same as `python -m app.main`."""
import multiprocessing

from app.main import main

if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()
