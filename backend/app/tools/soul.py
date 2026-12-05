"""A voice note whose write authority comes from the originating chat turn."""

from contextlib import contextmanager
from contextvars import ContextVar

from app.utils import verify_signature

TOOL = "save_voice_note"
_APPROVAL = ContextVar("soul_write_approval", default=None)
_OMITTED = object()


@contextmanager
def approved_write(revision: int, source: str):
    binding = _APPROVAL.set((revision, source))
    try:
        yield
    finally:
        _APPROVAL.reset(binding)


def save_voice_note(
    observation: str, replaces_revision=_OMITTED, *, replaces=_OMITTED, user, signature
):
    from app.services import soul_store

    args = {"observation": observation}
    if replaces_revision is not _OMITTED:
        args["replaces_revision"] = replaces_revision
    if replaces is not _OMITTED:
        args["replaces"] = replaces
    verify_signature(signature, user, TOOL, args)
    approval = _APPROVAL.get()
    if approval is None:
        raise PermissionError("Review this note in its originating chat.")
    revision, source = approval
    return soul_store.save_note(**args, expected_revision=revision, source=source)
