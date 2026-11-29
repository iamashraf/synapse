"""Versioned agent prompts: the registry, version files and frozen safety sections."""
from synapse.prompts.registry import PROMPTS_ROOT, Prompt, load_active, prompt_pin, system_prompt

__all__ = ["PROMPTS_ROOT", "Prompt", "load_active", "prompt_pin", "system_prompt"]
