import logging


class GameLogHandler(logging.FileHandler):
    """File handler for the game's own log (gamelog.log), which run_series
    empties before each game so the file only ever holds the latest one.

    A distinct type so run_series can tell it apart from FileHandlers it does
    not own. pytest, for one, attaches its own FileHandler subclass to the root
    logger; truncating that destroys someone else's log, or raises EINVAL on
    Linux where it points at /dev/null by default.
    """

    def reset(self) -> None:
        """Discard everything logged so far."""
        self.acquire()
        try:
            if self.stream is not None:
                self.stream.seek(0)
                self.stream.truncate(0)
        finally:
            self.release()
