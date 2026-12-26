from pydantic import BaseModel


class PublicConfig(BaseModel):
    sample_mode: bool
