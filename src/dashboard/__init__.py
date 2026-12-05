"""Dashboard-only plugin: it registers no agent tools.

Hermes imports every directory under plugins/ as an agent plugin, so this
module exists to make that import succeed without adding tools that would
duplicate the mt5-tools plugin.
"""


def register(ctx) -> None:  # noqa: ARG001 - plugin contract
    return None
