"""Read-only discovery of the tool workspace in Documents."""

import codecs
import os
from pathlib import Path

from app.tools.local_files import scratch_workspace
from app.utils.device_visibility import is_owner_local_request
from fastapi import APIRouter, HTTPException, Query, Request

router = APIRouter()
PREVIEW_BYTES = 16 * 1024


def _list_files(root: Path, query: str) -> dict:
    """Search on demand and stop at the first match beyond the result cap."""
    matches = []
    query = query.casefold()
    for directory, folders, files in os.walk(root):
        parent = Path(directory)
        # Do not descend into hidden directories, symlinks or Windows junctions.
        folders[:] = sorted(
            name
            for name in folders
            if not name.startswith(".") and (parent / name).resolve() == parent / name
        )
        for name in sorted(files):
            file = parent / name
            path = file.relative_to(root).as_posix()
            if name.startswith(".") or query not in f"workspace/{path}".casefold():
                continue
            if file.resolve() != file or not file.is_file():
                continue
            if len(matches) == 100:
                return {"files": matches, "truncated": True}
            matches.append(path)
    return {"files": matches, "truncated": False}


def _preview(root: Path, path: str) -> dict:
    relative = Path(path)
    if (
        relative.anchor
        or ":" in path
        or "\x00" in path
        or any(part.startswith(".") for part in relative.parts)
    ):
        raise HTTPException(404, "Workspace file not found.")
    file = root / relative
    if file.resolve() != file or not file.is_file():
        raise HTTPException(404, "Workspace file not found.")
    with file.open("rb") as stream:
        prefix = stream.read(PREVIEW_BYTES + 1)
    truncated = len(prefix) > PREVIEW_BYTES
    try:
        # A bounded read can split a multibyte character at the preview boundary.
        text = codecs.getincrementaldecoder("utf-8-sig")().decode(
            prefix[:PREVIEW_BYTES], final=not truncated
        )
    except UnicodeDecodeError:
        raise HTTPException(415, "Preview is available for UTF-8 text files.")
    if "\x00" in text:
        raise HTTPException(415, "Preview is available for UTF-8 text files.")
    return {"text": text, "truncated": truncated}


@router.get("/scratch", include_in_schema=False)
@router.get("/documents/workspace")
def browse_workspace_files(
    request: Request, q: str = Query("", max_length=256), path: str | None = None
):
    if not is_owner_local_request(request):
        raise HTTPException(
            403, "Open Documents on this device to see the Float workspace."
        )
    try:
        root = scratch_workspace()
        return _preview(root, path) if path is not None else _list_files(root, q)
    except FileNotFoundError:
        raise HTTPException(404, "Workspace file not found.")
    except (OSError, RuntimeError):
        raise HTTPException(403, "Unable to access the Float workspace.")
