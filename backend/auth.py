from config import TokenSettings, load_environment
from datetime import datetime, timedelta, timezone
import bcrypt
import jwt
import hashlib
import secrets


def _standalone_tokens() -> TokenSettings:
    load_environment()
    return TokenSettings.from_env()


def __getattr__(name):
    if name == "SECRET_KEY":
        return _standalone_tokens().secret_key
    if name == "ALGORITHM":
        return _standalone_tokens().algorithm
    raise AttributeError(name)


ACCESS_TOKEN_EXPIRE_MINUTES = 1440

def hash_password(password: str) -> str:
    # Pre-hash to bypass bcrypt's 72-byte truncation limit while preserving infinite entropy
    pre_hashed = hashlib.sha256(password.encode("utf-8")).hexdigest().encode("utf-8")
    hashed = bcrypt.hashpw(pre_hashed, bcrypt.gensalt())
    return hashed.decode("utf-8")

get_password_hash = hash_password

def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a plaintext password against a stored bcrypt hash, returning False on corrupted hashes."""
    if not plain_password or not isinstance(plain_password, str):
        return False
    if not hashed_password or not isinstance(hashed_password, str):
        return False
    try:
        pre_hashed = hashlib.sha256(plain_password.encode("utf-8")).hexdigest().encode("utf-8")
        return bcrypt.checkpw(pre_hashed, hashed_password.encode("utf-8"))
    except (ValueError, TypeError):
        return False

def create_access_token(data: dict, expires_delta: timedelta = None, *, settings: TokenSettings | None = None):
    settings = settings or _standalone_tokens()
    to_encode = data.copy()
    to_encode.setdefault("sid", secrets.token_hex(16))
    now = datetime.now(timezone.utc)
    expire = now + (expires_delta if expires_delta else timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES))
    to_encode.update({"iat": now, "exp": expire})
    return jwt.encode(to_encode, settings.secret_key, algorithm=settings.algorithm)

def decode_access_token(token: str, *, settings: TokenSettings | None = None):
    settings = settings or _standalone_tokens()
    try:
        return jwt.decode(token, settings.secret_key, algorithms=[settings.algorithm])
    except (jwt.PyJWTError, ValueError, TypeError, OverflowError, RecursionError):
        # Malformed claim values or JSON structure can escape PyJWTError.
        return None
