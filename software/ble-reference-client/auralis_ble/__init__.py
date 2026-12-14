"""AURALIS BLE reference client: protocol v1.3 decoder (decodes v1.0, v1.1 and v1.2 records too) (standard library only), session handling, a simulated
transport and an optional bleak radio transport. See ../README.md."""
from .protocol import PROTO_MAJOR, PROTO_MINOR  # noqa: F401

__version__ = "1.3.0"
