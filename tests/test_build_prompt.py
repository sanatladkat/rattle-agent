import pathlib, sys, tempfile, unittest
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scripts"))
import build_prompt as b


class T(unittest.TestCase):
    def test_build_order_and_separator(self):
        out = b.build("BASE\n\n", "\nEXTRA\n")
        self.assertEqual(out, "BASE\n\nEXTRA\n")

    def test_estimate(self):
        self.assertEqual(b.estimate_tokens("x" * 400), 100)

    def test_supplement_within_budget(self):
        text = b.EXTRA.read_text(encoding="utf-8")
        self.assertLessEqual(b.estimate_tokens(text), 900)

    def test_main_writes_file(self):
        if not b.BASE.is_file():
            self.skipTest("skills-cache not present")
        with tempfile.TemporaryDirectory() as d:
            out = pathlib.Path(d) / "sub" / "p.md"
            self.assertEqual(b.main([str(out)]), 0)
            got = out.read_text(encoding="utf-8")
            self.assertTrue(got.startswith(b.BASE.read_text(encoding="utf-8").rstrip("\n")))
            self.assertTrue(got.rstrip().endswith(b.EXTRA.read_text(encoding="utf-8").rstrip()))


if __name__ == "__main__":
    unittest.main()
