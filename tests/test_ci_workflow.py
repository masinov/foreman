"""CI's own settings do not break the tests it runs (FOR-F416)."""

from __future__ import annotations

import re
from pathlib import Path

from foreman.store.addresses import address_secrets

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"


def test_cis_database_password_is_not_a_word_foreman_prints():
    """A message has every occurrence of the password hidden, Foreman's own words too."""

    text = WORKFLOW.read_text(encoding="utf-8")
    addresses = re.findall(r"FOREMAN_TEST_POSTGRES_URL:\s*(\S+)", text)
    passwords = set(re.findall(r"POSTGRES_PASSWORD:\s*(\S+)", text))
    assert addresses and passwords, "the workflow no longer names its database this way"
    assert {secret for address in addresses for secret in address_secrets(address)} == passwords

    sources = sorted((ROOT / "foreman").rglob("*.py"))
    assert sources
    for password in passwords:
        said_in = [str(p.relative_to(ROOT)) for p in sources if password in p.read_text(encoding="utf-8")]
        assert said_in == [], f"CI's database password {password!r} is in Foreman's own text"
