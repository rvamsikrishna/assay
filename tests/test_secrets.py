from __future__ import annotations

import re
from pathlib import Path

import pytest

from assay import secrets
from assay.secrets import SecretFormatError, SecretKind, SecretMissingError, SecretRef
from tests.conftest import ANTHROPIC_KEY, CLASSIC_TOKEN, READ_TOKEN, WRITE_TOKEN, MemoryKeyring

SRC = Path(__file__).resolve().parents[1] / "src" / "assay"

# Modules allowed to read the GitHub write token. Keep this list short; see secrets.py.
# posting.py is the post-review handler; secrets_check.py only calls GET /user with it.
WRITE_TOKEN_READERS = {"secrets.py", "secrets_check.py", "posting.py"}


class TestSecretRef:
    def test_github_kinds_need_an_owner(self) -> None:
        with pytest.raises(ValueError, match="needs a valid GitHub owner"):
            SecretRef(SecretKind.GITHUB_READ)

    @pytest.mark.parametrize("owner", ["", "-abc", "abc-", "a--b", "a b", "x" * 40, "a/b"])
    def test_rejects_invalid_owner(self, owner: str) -> None:
        with pytest.raises(ValueError, match="needs a valid GitHub owner"):
            SecretRef(SecretKind.GITHUB_WRITE, owner)

    def test_owner_is_case_insensitive(self) -> None:
        ref = SecretRef(SecretKind.GITHUB_READ, "RVamsiKrishna")
        assert ref.owner == "rvamsikrishna"
        assert ref == SecretRef(SecretKind.GITHUB_READ, "rvamsikrishna")
        assert ref.key == "github-read:rvamsikrishna"

    def test_anthropic_is_not_per_owner(self) -> None:
        with pytest.raises(ValueError, match="not per-owner"):
            SecretRef(SecretKind.ANTHROPIC, "someone")
        assert SecretRef(SecretKind.ANTHROPIC).key == "anthropic"

    def test_describe(self) -> None:
        assert SecretRef(SecretKind.GITHUB_WRITE, "o").describe() == (
            "GitHub write token (post reviews) for o"
        )
        assert SecretRef(SecretKind.ANTHROPIC).describe() == "Anthropic API key"


class TestValidate:
    def test_strips_surrounding_whitespace(self) -> None:
        assert secrets.validate(SecretKind.GITHUB_READ, f"  {READ_TOKEN}\r\n") == (READ_TOKEN, [])

    @pytest.mark.parametrize("value", ["", "   ", "\n"])
    def test_rejects_empty(self, value: str) -> None:
        with pytest.raises(SecretFormatError, match="empty"):
            secrets.validate(SecretKind.ANTHROPIC, value)

    def test_rejects_inner_whitespace(self) -> None:
        with pytest.raises(SecretFormatError, match="whitespace"):
            secrets.validate(SecretKind.GITHUB_READ, f"{READ_TOKEN}\n{WRITE_TOKEN}")

    def test_classic_github_token_is_accepted_with_warning(self) -> None:
        cleaned, warnings = secrets.validate(SecretKind.GITHUB_READ, CLASSIC_TOKEN)
        assert cleaned == CLASSIC_TOKEN
        assert len(warnings) == 1
        assert "classic token" in warnings[0]

    @pytest.mark.parametrize("value", ["gho_oauthtoken123456", ANTHROPIC_KEY, "token"])
    def test_rejects_other_github_formats(self, value: str) -> None:
        with pytest.raises(SecretFormatError, match="github_pat_"):
            secrets.validate(SecretKind.GITHUB_WRITE, value)

    @pytest.mark.parametrize("value", [READ_TOKEN, "sk-proj-abc"])
    def test_rejects_non_anthropic_key(self, value: str) -> None:
        with pytest.raises(SecretFormatError, match="sk-ant-"):
            secrets.validate(SecretKind.ANTHROPIC, value)


class TestMask:
    def test_keeps_prefix_and_last_four(self) -> None:
        assert secrets.mask(READ_TOKEN) == "github_pat_****1234"
        assert secrets.mask(CLASSIC_TOKEN) == "ghp_****9999"
        assert secrets.mask(ANTHROPIC_KEY) == "sk-ant-****4321"

    def test_unknown_prefix(self) -> None:
        assert secrets.mask("abcdefghijklmnop") == "****mnop"

    def test_short_values_are_fully_hidden(self) -> None:
        assert secrets.mask("short") == "****"

    def test_mask_never_contains_the_secret_body(self) -> None:
        assert "readread" not in secrets.mask(READ_TOKEN)


class TestStore:
    def test_round_trip(self, memory_keyring: MemoryKeyring) -> None:
        assert secrets.set_secret(SecretRef(SecretKind.GITHUB_READ, "Owner"), READ_TOKEN) == []
        secrets.set_secret(SecretRef(SecretKind.GITHUB_WRITE, "owner"), WRITE_TOKEN)
        secrets.set_secret(SecretRef(SecretKind.ANTHROPIC), f" {ANTHROPIC_KEY} ")

        assert secrets.get_github_read_token("owner") == READ_TOKEN
        assert secrets.get_github_write_token("OWNER") == WRITE_TOKEN
        assert secrets.get_anthropic_api_key() == ANTHROPIC_KEY
        assert memory_keyring.store[("assay", "github-read:owner")] == READ_TOKEN

    def test_invalid_value_is_not_stored(self, memory_keyring: MemoryKeyring) -> None:
        with pytest.raises(SecretFormatError):
            secrets.set_secret(SecretRef(SecretKind.ANTHROPIC), "nope")
        assert memory_keyring.store == {}

    def test_returns_warnings(self) -> None:
        warnings = secrets.set_secret(SecretRef(SecretKind.GITHUB_READ, "o"), CLASSIC_TOKEN)
        assert warnings
        assert secrets.is_set(SecretRef(SecretKind.GITHUB_READ, "o"))

    @pytest.mark.parametrize(
        ("first", "second"),
        [
            (SecretKind.GITHUB_READ, SecretKind.GITHUB_WRITE),
            (SecretKind.GITHUB_WRITE, SecretKind.GITHUB_READ),
        ],
    )
    def test_read_and_write_tokens_must_differ(self, first: SecretKind, second: SecretKind) -> None:
        secrets.set_secret(SecretRef(first, "o"), READ_TOKEN)
        with pytest.raises(SecretFormatError, match="must be different"):
            secrets.set_secret(SecretRef(second, "o"), READ_TOKEN)
        assert not secrets.is_set(SecretRef(second, "o"))

    def test_same_token_allowed_for_different_owners(self) -> None:
        secrets.set_secret(SecretRef(SecretKind.GITHUB_READ, "a"), READ_TOKEN)
        secrets.set_secret(SecretRef(SecretKind.GITHUB_READ, "b"), READ_TOKEN)
        assert secrets.github_owners() == ["a", "b"]

    def test_replacing_a_value(self) -> None:
        ref = SecretRef(SecretKind.GITHUB_READ, "o")
        secrets.set_secret(ref, READ_TOKEN)
        secrets.set_secret(ref, CLASSIC_TOKEN)
        assert secrets.get_github_read_token("o") == CLASSIC_TOKEN

    def test_missing_secret_explains_how_to_set_it(self) -> None:
        with pytest.raises(
            SecretMissingError, match=re.escape("secrets set github-read --owner o")
        ):
            secrets.get_github_read_token("o")
        with pytest.raises(SecretMissingError, match=re.escape("secrets set anthropic")):
            secrets.get_anthropic_api_key()

    def test_masked_value(self) -> None:
        ref = SecretRef(SecretKind.ANTHROPIC)
        assert secrets.masked_value(ref) is None
        secrets.set_secret(ref, ANTHROPIC_KEY)
        assert secrets.masked_value(ref) == "sk-ant-****4321"


class TestDeleteAndOwnerIndex:
    def test_delete_missing_returns_false(self) -> None:
        assert not secrets.delete_secret(SecretRef(SecretKind.ANTHROPIC))

    def test_owner_stays_indexed_while_any_token_remains(
        self, memory_keyring: MemoryKeyring
    ) -> None:
        secrets.set_secret(SecretRef(SecretKind.GITHUB_READ, "o"), READ_TOKEN)
        secrets.set_secret(SecretRef(SecretKind.GITHUB_WRITE, "o"), WRITE_TOKEN)
        secrets.set_secret(SecretRef(SecretKind.GITHUB_READ, "other"), READ_TOKEN)

        assert secrets.delete_secret(SecretRef(SecretKind.GITHUB_READ, "o"))
        assert secrets.github_owners() == ["o", "other"]

        assert secrets.delete_secret(SecretRef(SecretKind.GITHUB_WRITE, "o"))
        assert secrets.github_owners() == ["other"]

        assert secrets.delete_secret(SecretRef(SecretKind.GITHUB_READ, "other"))
        assert secrets.github_owners() == []
        assert memory_keyring.store == {}

    def test_deleting_anthropic_key_leaves_owners_alone(self) -> None:
        secrets.set_secret(SecretRef(SecretKind.GITHUB_READ, "o"), READ_TOKEN)
        secrets.set_secret(SecretRef(SecretKind.ANTHROPIC), ANTHROPIC_KEY)
        assert secrets.delete_secret(SecretRef(SecretKind.ANTHROPIC))
        assert secrets.github_owners() == ["o"]

    def test_empty_index_removal_tolerates_missing_entry(
        self, memory_keyring: MemoryKeyring
    ) -> None:
        secrets.set_secret(SecretRef(SecretKind.GITHUB_READ, "o"), READ_TOKEN)
        del memory_keyring.store[("assay", "_index:github-owners")]
        assert secrets.delete_secret(SecretRef(SecretKind.GITHUB_READ, "o"))
        assert secrets.github_owners() == []


class TestLegacyService:
    """Secrets stored under the app's old name (prwb) are found and copied to the new one."""

    def test_old_values_are_read_and_copied_forward(self, memory_keyring: MemoryKeyring) -> None:
        memory_keyring.store[("prwb", "github-read:o")] = READ_TOKEN
        memory_keyring.store[("prwb", "_index:github-owners")] = "o"

        assert secrets.github_owners() == ["o"]
        assert secrets.get_github_read_token("o") == READ_TOKEN
        assert memory_keyring.store[("assay", "github-read:o")] == READ_TOKEN
        assert memory_keyring.store[("assay", "_index:github-owners")] == "o"

    def test_new_value_wins(self, memory_keyring: MemoryKeyring) -> None:
        memory_keyring.store[("prwb", "anthropic")] = "sk-ant-old-old-old-old-old"
        secrets.set_secret(SecretRef(SecretKind.ANTHROPIC), ANTHROPIC_KEY)
        assert secrets.get_anthropic_api_key() == ANTHROPIC_KEY

    def test_delete_removes_both_copies(self, memory_keyring: MemoryKeyring) -> None:
        memory_keyring.store[("prwb", "github-read:o")] = READ_TOKEN
        memory_keyring.store[("prwb", "_index:github-owners")] = "o"
        assert secrets.delete_secret(SecretRef(SecretKind.GITHUB_READ, "o"))
        assert secrets.github_owners() == []
        assert memory_keyring.store == {}


def test_write_token_is_read_only_by_allowed_modules() -> None:
    """PLAN.md: the write token is read by exactly one code path (plus the read-only check)."""
    readers = {
        path.name
        for path in SRC.rglob("*.py")
        if "get_github_write_token" in path.read_text(encoding="utf-8")
    }
    assert readers <= WRITE_TOKEN_READERS, f"unexpected write-token readers: {readers}"


def test_no_module_reads_keyring_directly_except_secrets() -> None:
    offenders = {
        path.name
        for path in SRC.rglob("*.py")
        if path.name != "secrets.py" and "get_password" in path.read_text(encoding="utf-8")
    }
    assert offenders == set()
