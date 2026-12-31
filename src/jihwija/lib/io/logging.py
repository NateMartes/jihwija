import logging
import sys
from collections.abc import Iterator
from contextlib import contextmanager


VERBOSE = logging.INFO - 1
logging.addLevelName(VERBOSE, "VERBOSE")

logger = logging.getLogger("jihwija")
logger.propagate = False
logger.setLevel(logging.INFO)

_stdout = logging.StreamHandler(sys.stdout)
_stdout.addFilter(lambda record: record.levelno == logging.INFO)
logger.addHandler(_stdout)

_stderr = logging.StreamHandler(sys.stderr)
_stderr.addFilter(lambda record: record.levelno != logging.INFO)
_stderr.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
logger.addHandler(_stderr)


@contextmanager
def configure_logging(*, debug: bool, verbose: bool) -> Iterator[logging.Logger]:
    """Use the current CLI's log level and output streams until the command finishes."""
    previous_level = logger.level
    previous_stdout = _stdout.setStream(sys.stdout)
    previous_stderr = _stderr.setStream(sys.stderr)
    if debug:
        logger.setLevel(logging.DEBUG)
    elif verbose:
        logger.setLevel(VERBOSE)
    else:
        logger.setLevel(logging.INFO)
    try:
        yield logger
    finally:
        logger.setLevel(previous_level)
        if previous_stdout is not None:
            _stdout.setStream(previous_stdout)
        if previous_stderr is not None:
            _stderr.setStream(previous_stderr)


def die(message: str, code: int = 1) -> None:
    """Log an error and exit with the given status."""
    logger.error("%s", message)
    raise SystemExit(code)
