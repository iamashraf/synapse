"""Removing the bootstrap password from its file once the superuser has changed it."""
import json
import logging
import os

from synapse import seedfile

log = logging.getLogger("synapse.console")
SECTION = "bootstrap"


def after_first_change(path) -> None:
    """Drop the [bootstrap] section; an emptied file is forgotten. A failure is logged and never fails the request."""
    if not path:
        return
    try:
        seedfile.remove_section(path, SECTION)
        if os.stat(path).st_size == 0:
            seedfile.forget(path)
    except (seedfile.SeedFileError, OSError) as e:
        log.warning(json.dumps({"event": "bootstrap_cleanup_failed", "error_type": type(e).__name__}))
