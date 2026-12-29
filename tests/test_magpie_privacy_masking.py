import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "backend"))
import magpie_optimizer


class MagpiePrivacyMaskingTests(unittest.TestCase):
    def setUp(self):
        self.config = {
            "privacy_masking": {
                "mask_secrets": True,
                "mask_personal": True,
                "mask_private_ip": True,
                "never_mask": ["example.com", "127.0.0.1"],
                "custom_words": [],
            }
        }

    def test_masks_credentials_personal_data_and_private_networks(self):
        text = (
            "email=synthetic@privacy-demo.invalid\n"
            "card=4111 1111 1111 1111\n"
            "bank=银行账号: 6217000010001234567\n"
            "ip=10.77.77.9\n"
            "cookie=Cookie: demo-session-value-1234567890\n"
            "jwt=eyJdemoheader1234.eyJdemopayload1234.demo_signature_1234567890\n"
            "key=" + "sk-" + "A" * 20
        )

        result = magpie_optimizer.mask_text(text, self.config)
        masked = result["masked"]

        for raw in (
            "synthetic@privacy-demo.invalid",
            "4111 1111 1111 1111",
            "6217000010001234567",
            "10.77.77.9",
            "demo-session-value-1234567890",
            "eyJdemoheader1234.eyJdemopayload1234.demo_signature_1234567890",
            "sk-" + "A" * 20,
        ):
            self.assertNotIn(raw, masked)
        kinds = {finding["kind"] for finding in result["findings"]}
        self.assertTrue(
            {"EMAIL", "PAYMENT_CARD", "BANK_ACCOUNT", "IP", "COOKIE", "JWT", "API_KEY"}.issubset(kinds)
        )
        self.assertEqual(magpie_optimizer.restore_text(masked, result["restore_map"]), text)

    def test_invalid_long_number_and_never_mask_values_remain_visible(self):
        text = "number=1234567890123 host=127.0.0.1 contact=user@example.com"
        result = magpie_optimizer.mask_text(text, self.config)
        self.assertEqual(result["masked"], text)
        self.assertEqual(result["count"], 0)

    def test_preconfigured_example_domain_is_masked_unless_allowlisted(self):
        text = "contact=synthetic@example.invalid"
        result = magpie_optimizer.mask_text(text, self.config)
        self.assertNotIn("synthetic@example.invalid", result["masked"])
        self.assertEqual(result["findings"][0]["kind"], "EMAIL")

    def test_short_allowlist_word_does_not_suppress_a_longer_secret(self):
        config = {
            "privacy_masking": {
                "mask_secrets": True,
                "mask_personal": True,
                "mask_private_ip": True,
                "never_mask": ["demo"],
                "custom_words": [],
            }
        }
        text = "password=demo-credential-value"
        result = magpie_optimizer.mask_text(text, config)
        self.assertNotIn("demo-credential-value", result["masked"])
        self.assertEqual(result["findings"][0]["kind"], "PASSWORD")


if __name__ == "__main__":
    unittest.main()
