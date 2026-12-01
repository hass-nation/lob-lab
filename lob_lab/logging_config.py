"""Small opt-in logging configuration helper."""

import logging


def configure_logging(level: int = logging.INFO) -> None:
    """Configure concise package logging without changing it on import."""
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
