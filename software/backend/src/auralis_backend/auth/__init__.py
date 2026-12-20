"""Application authentication and authorisation (ADR-B11): local credentials, the operation-permission matrix, rate
limits, the persisted credential state and WebSocket ticket admission. No account system, no remote identity
provider and no token format with embedded claims: every credential is an opaque random value checked against the
gateway's own state."""
