"""Write maintenance undo records before changing any rows or files."""

import json
import os
from pathlib import Path


def write(undo_file, record, *, indent=None):
    """Return only after the new record has been flushed and synced."""
    undo_file = Path(undo_file)
    # If creation fails, an existing record belongs to another run.
    output = undo_file.open("x", encoding="utf-8")
    try:
        with output:
            json.dump(record, output, indent=indent)
            output.flush()
            os.fsync(output.fileno())
    except BaseException as error:
        remove_unused(undo_file, error)
        raise


def remove_unused(undo_file, error):
    """Report cleanup failures without hiding the original error."""
    undo_file = Path(undo_file)
    try:
        undo_file.unlink(missing_ok=True)
    except OSError as left:
        if not isinstance(error, Exception):
            # an interrupt goes on as it is
            return
        said = str(error)
        if "Nothing was changed" not in said:
            said = f"{said.rstrip('.')}. Nothing was changed."
        raise ValueError(
            f"{said} The undo file {undo_file} could not be removed"
            f" ({left.strerror or left}): nothing needs it, and it is safe to"
            " delete."
        ) from error
