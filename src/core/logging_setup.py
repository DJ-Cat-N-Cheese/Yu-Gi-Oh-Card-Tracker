import logging
import logging.handlers
import os

FORMAT = logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s', datefmt='%Y-%m-%d %H:%M:%S')


def note_in_log(message: str) -> None:
    """One line in the log file only, for what ends the start before logging is set up."""
    try:
        os.makedirs("logs", exist_ok=True)
        handler = logging.FileHandler(os.path.join("logs", "app.log"), encoding="utf-8")
    except OSError:
        return  # the console has it
    handler.setFormatter(FORMAT)
    handler.handle(logging.makeLogRecord({"name": "main", "levelname": "ERROR", "levelno": logging.ERROR, "msg": message}))
    handler.close()


def setup_logging():
    log_dir = "logs"
    if not os.path.exists(log_dir):
        os.makedirs(log_dir)

    log_file = os.path.join(log_dir, "app.log")

    # Get the root logger
    logger = logging.getLogger()
    logger.setLevel(logging.INFO)

    # Check if handlers are already configured to avoid duplicates
    if logger.hasHandlers():
        return

    # Create console handler
    c_handler = logging.StreamHandler()
    c_handler.setLevel(logging.INFO)

    # Create file handler (Rotating: 10MB, keep 5 backups)
    f_handler = logging.handlers.RotatingFileHandler(log_file, maxBytes=10*1024*1024, backupCount=5, encoding='utf-8')
    f_handler.setLevel(logging.INFO)

    c_handler.setFormatter(FORMAT)
    f_handler.setFormatter(FORMAT)

    # Add handlers to the logger
    logger.addHandler(c_handler)
    logger.addHandler(f_handler)
