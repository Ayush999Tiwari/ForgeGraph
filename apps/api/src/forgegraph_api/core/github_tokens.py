from cryptography.fernet import Fernet, InvalidToken

from forgegraph_api.core.config import settings

fernet = Fernet(settings.github_token_encryption_key.encode("utf-8"))


def encrypt_github_token(token: str) -> str:
    encrypted_token = fernet.encrypt(token.encode("utf-8"))
    return encrypted_token.decode("utf-8")


def decrypt_github_token(encrypted_token: str) -> str:
    try:
        decrypted_token = fernet.decrypt(encrypted_token.encode("utf-8"))
    except InvalidToken as exc:
        raise ValueError("Unable to decrypt GitHub token.") from exc
    return decrypted_token.decode("utf-8")
