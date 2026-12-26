"""The contract suite (agents_office.testing) against the local implementations: PushSource, the bundled seed, the bundled frontend."""
from agents_office.testing import (  # noqa: F401  (fixtures: the plugin's defaults)
    ingest_authenticator,
    ingest_tokens,
    key_provider,
    seed_doc,
    source_factory,
    static_dirs,
)
from agents_office.testing.suite import *  # noqa: F401,F403
