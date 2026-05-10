"""Shadow mode runs both impls and logs disagreements > 1e-10."""
import logging
import os
import sys

import pytest

from core.types import OptionType
from core.vol_surface import VolSurface
from engine.quote_engine import QuoteEngine


def test_shadow_mode_logs_no_disagreement_for_identical_inputs(monkeypatch, caplog):
    monkeypatch.setenv("PERENNIA_QUOTE_SHADOW", "1")
    # Module reload so flag is read at construction.
    for m in list(sys.modules.keys()):
        if m.startswith("engine.quote_engine"):
            del sys.modules[m]
    from engine.quote_engine import QuoteEngine as QE
    qe = QE(vol_surface=VolSurface())
    with caplog.at_level(logging.WARNING, logger="engine.quote_engine"):
        _ = qe.quote("BTC", 50000.0, 50000.0, OptionType.CALL)
    # No WARNING-level "shadow disagreement" entries.
    assert not any("shadow_disagreement" in r.message for r in caplog.records)
