"""Legacy configuration bootstrap retained without embedded credentials.

The application loads settings from its process environment or a local .env
file through pydantic-settings. Keep secrets out of this source file.
"""


def load_info_env() -> None:
    """Compatibility no-op for older imports of the former secret loader."""
    return None


load_info_env()
