"""Send only lifecycle and inference timing records to the journal."""

import logging
import syslog

import uvicorn


class JournalHandler(logging.Handler):
    def emit(self, record):
        if record.name == "app.inference_trace" and record.msg.startswith("inference request="):
            syslog.syslog(syslog.LOG_INFO, record.getMessage())
        elif record.name == "uvicorn.error" and record.msg in {
            "Application startup complete.",
            "Application shutdown complete.",
        }:
            syslog.syslog(syslog.LOG_INFO, record.msg)
        elif record.levelno >= logging.WARNING:
            syslog.syslog(syslog.LOG_WARNING, f"{record.name}: {record.levelname}")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, handlers=[JournalHandler()])
    uvicorn.run(
        "app.main:app",
        host="127.0.0.1",
        port=18082,
        access_log=False,
        log_config=None,
        timeout_graceful_shutdown=25,
    )
