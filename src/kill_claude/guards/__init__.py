"""Universal CI/hook guards and Top-20 language/framework Anthropic ban generators."""

from kill_claude.guards.registry import TOP_20_STACKS, detect_stacks, install_guards
from kill_claude.guards.universal import generate_universal_guards

__all__ = ["TOP_20_STACKS", "detect_stacks", "generate_universal_guards", "install_guards"]
