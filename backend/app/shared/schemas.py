from typing import Literal
from uuid import UUID

from pydantic import BaseModel


class Health(BaseModel):
    status: Literal["ok"]


class User(BaseModel):
    id: UUID
    email: str
