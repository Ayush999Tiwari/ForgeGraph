
import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict


class ExecutionLogResponse(BaseModel):
    id: uuid.UUID
    execution_id: uuid.UUID
    level: str
    event: str
    message: str
    details: dict[str, Any] | None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)
