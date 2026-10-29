"""One file per agency, each describing its own journey through that portal.

Importing this registers them, which is what lets `filings.yaml` name an agent
by name. A second agency is a second file beside `edd_ca.py` and one more entry
in `AGENTS`, and nothing else.
"""

from agent.agents.edd_ca import EddCalifornia

AGENTS = (EddCalifornia,)
