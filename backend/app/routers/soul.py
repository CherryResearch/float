"""Owner controls for Float's voice notes."""

from contextlib import contextmanager
from sqlite3 import Error as DatabaseError
from typing import Annotated

from app.services import soul_store
from app.utils.device_visibility import is_owner_local_request
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field


def require_owner(request: Request):
    if not is_owner_local_request(request):
        raise HTTPException(403, "Open Float on this device to manage its voice.")


router = APIRouter(prefix="/soul", dependencies=[Depends(require_owner)])
Revision = Annotated[int, Field(ge=0)]


class SoulUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: Revision
    enabled: bool | None = None
    use_in_chat: bool | None = None
    local_only: bool | None = None
    text: str | None = Field(None, max_length=soul_store.MAX_TEXT)
    restore_revision: Revision | None = None


@contextmanager
def store_errors():
    try:
        yield
    except soul_store.RevisionConflict as exc:
        raise HTTPException(409, str(exc))
    except KeyError:
        raise HTTPException(404, "Unknown voice revision.")
    except UnicodeError:
        raise HTTPException(422, "Save soul.md as UTF-8 text.")
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    except (OSError, DatabaseError):
        raise HTTPException(503, "Float could not access its local voice files.")


@router.get("")
def read_soul():
    with store_errors():
        return soul_store.read_state()


@router.get("/revisions/{revision}")
def read_revision(revision: int):
    with store_errors():
        return soul_store.read_revision(revision)


@router.patch("")
def update_soul(update: SoulUpdate):
    with store_errors():
        return soul_store.update(**update.model_dump())
