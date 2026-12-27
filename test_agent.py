import unittest
from agent import parse_deadline, tool_convert_deadline

class ParseTests(unittest.TestCase):
    def test_pst_to_jakarta(self):
        r = tool_convert_deadline("December 27, 2026 at 11:59 PM PST", strict_iso=False)
        self.assertTrue(r["jakarta"].startswith("2026-12-28T14:59"))
    def test_wib(self):
        r = tool_convert_deadline("28 Dec 2026 03:00 WIB", strict_iso=False)
        self.assertTrue(r["jakarta"].startswith("2026-12-28T03:00"))
    def test_long_month_comma(self):
        r = tool_convert_deadline("December 28, 2026 22:59 WIB", strict_iso=False)
        self.assertTrue(r["jakarta"].startswith("2026-12-28T22:59"))
    def test_offset_suffix(self):
        r = tool_convert_deadline("31 Dec 2026 19:00 +07:00", strict_iso=False)
        self.assertTrue(r["jakarta"].startswith("2026-12-31T19:00"))
    def test_naive_rejects_human(self):
        with self.assertRaises(ValueError):
            parse_deadline("December 27, 2026 at 11:59 PM PST", strict_iso=True)
    def test_et_dst_aware(self):
        r = tool_convert_deadline("December 30, 2026 11:59 PM ET", strict_iso=False)
        self.assertTrue(r["jakarta"].startswith("2026-12-31T11:59"))

if __name__ == "__main__":
    unittest.main()
