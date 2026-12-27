import importlib.util
import unittest
from pathlib import Path

MODULE = Path(__file__).parents[2] / "deployment/oracle/awarespan_ssh_policy.py"
spec = importlib.util.spec_from_file_location("awarespan_ssh_policy", MODULE)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

class AwarespanPolicyInstallerTests(unittest.TestCase):
    def test_merge_preserves_other_policies_and_scopes_awarespan(self):
        existing = {"version": 1, "policies": {"other-host": {"target": "other-host", "unrestricted_shell": False}}}
        merged = module.merged_policy(existing)
        self.assertEqual(merged["policies"]["other-host"], existing["policies"]["other-host"])
        grant = merged["policies"][module.POLICY_ID]
        self.assertEqual(grant["target"], "awarespan-training")
        self.assertEqual(grant["node_id"], "pi5")
        self.assertEqual(grant["allowed_client_ids"], ["oauth-7555f9201071d30019d85cbc"])
        self.assertEqual(grant["allowed_users"], ["hermes-owner"])
        self.assertEqual(grant["policy_mode"], "persistent")
        self.assertTrue(grant["unrestricted_shell"])
        self.assertTrue(grant["skip_per_command_approval"])
        self.assertNotIn("expires_at", grant)

    def test_merge_refuses_unknown_schema(self):
        with self.assertRaises(ValueError):
            module.merged_policy({"version": 2, "policies": {}})

    def test_merge_replaces_only_its_own_policy_id(self):
        merged = module.merged_policy({"version": 1, "policies": {module.POLICY_ID: {"expires_at": "old"}, "keep": {"x": 1}}})
        self.assertNotIn("expires_at", merged["policies"][module.POLICY_ID])
        self.assertEqual(merged["policies"]["keep"], {"x": 1})

if __name__ == "__main__":
    unittest.main()
