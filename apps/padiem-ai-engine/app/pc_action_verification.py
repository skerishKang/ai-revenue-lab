"""Compatibility exports for the PC filesystem postcondition verifier."""
from padiem_ai_core.pc_action_verification import (
    mutation_observation, unavailable_action, verify_pc_action,
)

__all__ = ["mutation_observation", "unavailable_action", "verify_pc_action"]
