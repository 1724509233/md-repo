"""Cross-layer vocabulary constants (card 13, 族一).

Pure literals shared by bottom and upper layers — the ``server/core``
"true sink" rule (R5 core: core ⊄ anything) holds by construction: this
module imports nothing.

Why here: ``config`` may not import ``services``/``agent`` upward
(``server/config`` pinned into ``_FORBIDDEN_EDGES``, card 13c), yet the
config verbs whitelist (bottom layer) and the propose tool family
(application layer) need ONE source of truth for the proposal vocabulary.
(The proposals-zone directory constant ``PROPOSALS_DIR`` was retired with
the zone — spec 2026-12-07-suggestions-retirement: the proposal channel
is ledger-only, zero file landing.)
"""
from __future__ import annotations

# The v2 verb table (the propose tools' payload validators + the config
# verbs whitelist both read this).
VALID_TYPES = frozenset({"entity_index", "relatedness", "summary", "errata", "reminder"})

# The split propose tool family (spec 2026-11-26 §3.3, D1): one strongly
# typed tool per proposal type, registered under these names. Literal order
# follows the verb list (entity_index / relatedness / summary / errata /
# reminder).
PROPOSE_FAMILY = ("propose_entity_index", "propose_relatedness",
                  "propose_summary", "propose_errata", "propose_reminder")

# Whitelist-compat alias (D4): a config ``tools:`` entry that expands to the
# family — NOT a registered tool name. Lives in core so the config legal
# layer can read it without importing the agent package upward (R5).
PROPOSE_ALIAS = "propose"
