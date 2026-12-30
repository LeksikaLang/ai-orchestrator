from __future__ import annotations

import base64
import json
import os
import tempfile
import unittest
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from scripts.aimonster_keys import (
    decrypt_aimonster_value,
    find_aimonster_home,
    load_aimonster_keys,
)


def encrypted_value(value: str, key: bytes) -> str:
    nonce = os.urandom(12)
    combined = AESGCM(key).encrypt(nonce, value.encode("utf-8"), None)
    ciphertext, tag = combined[:-16], combined[-16:]
    return "enc:v1:{}:{}:{}".format(
        base64.b64encode(nonce).decode("ascii"),
        base64.b64encode(tag).decode("ascii"),
        base64.b64encode(ciphertext).decode("ascii"),
    )


def free_provider(slug: str, host: str, tier: str = "truly_free"):
    return {
        "slug": slug,
        "name": slug.upper(),
        "free_tier": tier,
        "base_url": f"https://{host}/v1",
        "openai_base_url": f"https://{host}/v1",
        "openai_compatible": True,
        "needs": [],
        "models": [{"id": f"{slug}-chat", "kind": "chat"}],
    }


class AIMonsterKeyImportTests(unittest.TestCase):
    def test_decrypt_matches_ai_monster_aes_256_gcm_format(self):
        master = os.urandom(32)
        value = encrypted_value("secret-provider-key", master)
        self.assertEqual(decrypt_aimonster_value(value, master), "secret-provider-key")

    def test_reads_enabled_supported_free_providers_and_checks_pinned_host(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            master = os.urandom(32)
            (home / "master.key").write_text(
                base64.b64encode(master).decode("ascii"), encoding="utf-8"
            )
            config = {
                "providers": {
                    "groq-cloud": {
                        "enabled": True,
                        "keys": [{
                            "id": "k_1",
                            "value": encrypted_value("groq-secret", master),
                            "host": "api.groq.com",
                        }],
                    },
                    "z-ai": {
                        "enabled": True,
                        "keys": [{
                            "id": "k_2",
                            "value": "plain-zai-secret",
                            "host": "api.z.ai",
                        }],
                    },
                    "disabled-provider": {
                        "enabled": False,
                        "keys": [{"value": "disabled-secret"}],
                    },
                    "trial-provider": {
                        "enabled": True,
                        "keys": [{"value": "trial-secret"}],
                    },
                    "wrong-host": {
                        "enabled": True,
                        "keys": [{
                            "value": "wrong-host-secret",
                            "host": "attacker.example",
                        }],
                    },
                }
            }
            (home / "config.json").write_text(json.dumps(config), encoding="utf-8")
            catalog = [
                free_provider("groq-cloud", "api.groq.com"),
                free_provider("z-ai", "api.z.ai", "rate_limited_free"),
                free_provider("disabled-provider", "disabled.example"),
                free_provider("trial-provider", "trial.example", "trial_credits"),
                free_provider("wrong-host", "trusted.example"),
            ]

            result = load_aimonster_keys(home=home, environ={}, catalog=catalog)

            self.assertEqual(result["keys"], {
                "groq-cloud": "groq-secret",
                "z-ai": "plain-zai-secret",
            })
            self.assertEqual(result["provider_names"], {
                "groq-cloud": "GROQ-CLOUD",
                "z-ai": "Z-AI",
            })
            self.assertEqual(result["skipped"]["disabled"], 1)
            self.assertEqual(result["skipped"]["not_supported_or_not_free"], 1)
            self.assertEqual(result["skipped"]["host_mismatch"], 1)

    def test_imports_only_one_key_per_provider(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            config = {
                "providers": {
                    "groq-cloud": {
                        "enabled": True,
                        "keys": [
                            {"value": "first-key"},
                            {"value": "second-key"},
                        ],
                    }
                }
            }
            (home / "config.json").write_text(json.dumps(config), encoding="utf-8")
            result = load_aimonster_keys(
                home=home,
                environ={},
                catalog=[free_provider("groq-cloud", "api.groq.com")],
            )
            self.assertEqual(result["keys"]["groq-cloud"], "first-key")

    def test_home_detection_prefers_new_home_and_honours_override(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / ".free-llm").mkdir()
            (root / ".aimonster").mkdir()
            self.assertEqual(find_aimonster_home(home=root, environ={}), root / ".aimonster")
            override = root / "custom-router-home"
            self.assertEqual(
                find_aimonster_home(
                    home=root,
                    environ={"FREE_LLM_HOME": str(override)},
                ),
                override,
            )
            self.assertEqual(
                find_aimonster_home(
                    home=root,
                    environ={"AIMONSTER_HOME": str(override)},
                ),
                override,
            )

    def test_encrypted_value_requires_master_key(self):
        with self.assertRaisesRegex(ValueError, "master key"):
            decrypt_aimonster_value("enc:v1:bad:bad:bad", None)


if __name__ == "__main__":
    unittest.main()
