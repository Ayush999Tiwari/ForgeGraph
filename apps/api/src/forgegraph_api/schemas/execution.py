
import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class ExecutionCreate(BaseModel):
    input: str = Field(min_length=1, max_length=50000)


class ExecutionResponse(BaseModel):
    id: uuid.UUID
    conversation_id: uuid.UUID
    status: str
    input: str
    output: str | None
    error_message: str | None
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)
