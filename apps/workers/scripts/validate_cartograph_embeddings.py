
from forgegraph_worker.cartograph.embedding_pipeline import (
    generate_repository_embeddings,
)

parsed_files = [
    {
        "file_path": "src/user.py",
        "symbols": [
            {
                "name": "UserService",
                "qualified_name": "UserService",
                "kind": "class",
                "source_range": {
                    "start_line": 1,
                    "end_line": 8,
                },
            }
        ],
        "source_code": (
            "class UserService:\n"
            "    def __init__(self, name):\n"
            "        self.name = name\n"
            "\n"
            "    def get_user(self):\n"
            "        return self.name\n"
            "\n"
            "    def delete_user(self):\n"
            "        self.name = None\n"
        ),
    }
]


embeddings_by_file = generate_repository_embeddings(parsed_files)

embeddings = embeddings_by_file["src/user.py"]

print("\nEMBEDDING VALIDATION")
print("=" * 50)
print("Files processed:", len(embeddings_by_file))
print("Chunks generated:", len(embeddings))

for embedding in embeddings:
    print(
        f"Chunk {embedding['chunk_index']}: "
        f"lines {embedding['start_line']}-{embedding['end_line']}"
    )
    print("Vector dimensions:", len(embedding["embedding"]))
    print("Model:", embedding["model_name"])

assert len(embeddings) > 0
assert all(len(item["embedding"]) == 384 for item in embeddings)

print("\nAll embedding validations passed.")
