import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict


class ExecutionAttemptResponse(BaseModel):
    id: uuid.UUID
    execution_id: uuid.UUID
    claim_generation: int
    status: str
    started_at: datetime
    finished_at: datetime | None
    error_message: str | None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)
