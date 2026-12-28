import hashlib
import json
import zipfile
from uuid import uuid4

from forgegraph_api.models.conversation import Conversation
from forgegraph_api.models.execution import Execution
from forgegraph_api.models.user import User


async def create_execution(db_session, status="completed"):
    user = User(
        email=f"{uuid4().hex}@example.com",
        password_hash="test-hash",
        is_active=True,
    )
    db_session.add(user)
    await db_session.flush()

    conversation = Conversation(
        user_id=user.id,
        title="Artifact download test",
    )
    db_session.add(conversation)
    await db_session.flush()

    execution = Execution(
        conversation_id=conversation.id,
        status=status,
        input="Generate a test artifact",
        runtime_profile="python",
    )
    db_session.add(execution)
    await db_session.flush()

    return user, execution


def create_archive(storage, execution, content=b"ForgeGraph artifact"):
    archive_path = storage / f"{execution.id}.zip"

    with zipfile.ZipFile(
        archive_path,
        "w",
        compression=zipfile.ZIP_DEFLATED,
    ) as archive:
        archive.writestr("result.txt", content)

    execution.output = json.dumps(
        {
            "artifacts": {
                "artifact_count": 1,
                "total_size_bytes": len(content),
                "skipped_files": 0,
                "artifacts": [
                    {
                        "path": "result.txt",
                        "size_bytes": len(content),
                        "sha256": hashlib.sha256(content).hexdigest(),
                        "mime_type": "text/plain",
                    }
                ],
                "archive": {
                    "filename": archive_path.name,
                    "size_bytes": archive_path.stat().st_size,
                    "sha256": hashlib.sha256(
                        archive_path.read_bytes()
                    ).hexdigest(),
                    "format": "zip",
                },
            }
        }
    )

    return archive_path


