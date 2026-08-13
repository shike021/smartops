"""Constants shared by the Center runtime and Cloud model contracts.

This module must stay dependency-free so Cloud images never need customer-local
Center code merely to validate a model request or response.
"""

AGENT_TYPES = (
    "supervisor",
    "observation",
    "detection",
    "diagnosis",
    "approval",
    "execution_verification",
    "interaction",
)

SAFE_RUNTIME_METADATA_FIELD_NAMES = frozenset(
    {"completion_tokens", "prompt_tokens", "token_count", "total_tokens"}
)
