import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class ConversationCreate(BaseModel):
    project_id: uuid.UUID | None = None
    title: str = Field(default="New conversation", max_length=255)
class ConversationResponse(BaseModel):
    id: uuid.UUID
    project_id: uuid.UUID | None
    title: str
    created_at: datetime
    updated_at: datetime
    model_config = ConfigDict(from_attributes=True)
class MessageCreate(BaseModel):
    content: str = Field(min_length=1, max_length=50000)
class MessageResponse(BaseModel):
    id: uuid.UUID
    conversation_id: uuid.UUID
    role: str
    content: str
    created_at: datetime
    model_config = ConfigDict(from_attributes=True)
