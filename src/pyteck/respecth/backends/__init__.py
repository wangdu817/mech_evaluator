"""Optional simulation backends; importing this package never loads Ansys."""
from .config import backend_name, validate_backend_config

__all__ = ["backend_name", "validate_backend_config"]
