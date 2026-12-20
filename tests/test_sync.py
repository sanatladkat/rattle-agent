import pathlib, sys, unittest
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scripts"))
import sync_skills as s

class T(unittest.TestCase):
    def test_strip_frontmatter(self):
        t = "---\nname: x\ndescription: y\n---\n\n# Title\nbody\n"
        self.assertEqual(s.strip_frontmatter(t), "# Title\nbody\n")

    def test_strip_only_leading_block(self):
        t = "# Title\n---\nnot front matter\n---\n"
        self.assertEqual(s.strip_frontmatter(t), t)

    def test_build_all_order_and_no_frontmatter(self):
        out = s.build_all("# Agents", {"antt": "A body", "rattle": "R body"})
        self.assertLess(out.index("# Agents"), out.index("A body"))
        self.assertLess(out.index("A body"), out.index("R body"))
        self.assertNotIn("name:", out)

    def test_build_all_subset(self):
        out = s.build_all("# Agents", {"antt": "A body", "rattle": "R body"}, ("antt",))
        self.assertIn("A body", out)
        self.assertNotIn("R body", out)

if __name__ == "__main__":
    unittest.main()
