from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "qinglong"))

import common
import supabase


class SupabaseConfigTests(unittest.TestCase):
    def test_service_role_key_requires_https_origin(self):
        with self.assertRaises(common.ConfigError):
            supabase.Script({"url": "http://project.example", "secret_key": "role-key"})

    def test_origin_cannot_redirect_key_through_path_or_userinfo(self):
        for url in (
            "https://project.example/proxy",
            "https://role-key@project.example",
        ):
            with self.subTest(url=url), self.assertRaises(common.ConfigError):
                supabase.Script({"url": url, "secret_key": "role-key"})


if __name__ == "__main__":
    unittest.main()
