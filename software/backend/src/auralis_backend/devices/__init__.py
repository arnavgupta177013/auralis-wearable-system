"""Device management and live telemetry (ADR-B08 and ADR-B11 amendments of 21 Dec 2026): discovery of AURALIS
advertisers, the registry of allow-listed devices, revocation, connection requests and the health, capability,
compatibility and live views with their freshness rule. Nothing here opens a radio: a transport is injected through
``create_app`` or absent."""
