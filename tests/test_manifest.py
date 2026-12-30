"""The manifest, as Home Assistant's own validation wants it."""

import json
from pathlib import Path

MANIFEST = Path(__file__).parents[1] / "custom_components/amplipi/manifest.json"


def test_keys_are_sorted():
    keys = list(json.loads(MANIFEST.read_text()))
    assert keys == ["domain", "name", *sorted(set(keys) - {"domain", "name"})]
