"""Tests for scripts/score.py and the benchmark tasks.

Tests that need the AnTT checker skip with a message when the binary is absent (set ANTT_BIN, or run them
where `antt` is installed; the tests use the same lookup as the scorer)."""
import contextlib, io, json, os, pathlib, shutil, subprocess, sys, tempfile, unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import score  # noqa: E402

TASKS = ROOT / "benchmark" / "tasks"
ALL_IDS = sorted(p.name for p in TASKS.iterdir() if p.is_dir())
ANTT = score.find_antt(None)
NEED_ANTT = unittest.skipUnless(ANTT, "antt checker binary not found: set ANTT_BIN to run these tests")


def make_ws(root, task, proofs=None, extra=None):
    """A workspace holding the task's skeleton (or `proofs` text) in src/Proofs.antt, plus `extra` {rel: text}."""
    ws = pathlib.Path(tempfile.mkdtemp(dir=root))
    (ws / "src").mkdir()
    text = proofs if proofs is not None else (TASKS / task / "project/src/Proofs.antt").read_text(encoding="utf-8")
    (ws / "src/Proofs.antt").write_text(text, encoding="utf-8", newline="\n")
    for rel, t in (extra or {}).items():
        p = ws / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(t, encoding="utf-8", newline="\n")
    return ws


def ref(task):
    return (TASKS / task / "reference/Proofs.antt").read_text(encoding="utf-8")


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name
        self.addCleanup(self._tmp.cleanup)

    def score(self, task, ws, **kw):
        return score.score(TASKS / task, ws, antt=ANTT, **kw)


class ScanUnit(unittest.TestCase):
    def test_holes_axioms_and_escapes_are_found(self):
        for bad in ("f = ?todo\n", "f = ?\n", "axiom a : Unit\n", "postulate p : Unit\n", "f = sorry\n",
                    "from Prim.Axiom use lem\n", "f = {! x !}\n", "unsafe f : Unit\n"):
            self.assertTrue(score.scan_source("x", bad), bad)

    def test_comments_and_text_are_not_scanned(self):
        ok = ('-- why? axiom? sorry\n{- a ?hole {- nested axiom -} still comment ? -}\n'
              'f = "a ? axiom"\ng = 1 -- done?\n')
        self.assertEqual(score.scan_source("x", ok), [])

    def test_names_that_contain_a_word_are_fine(self):
        self.assertEqual(score.scan_source("x", "axiomatic-ish = 1\nunsafe_free = 2\nadmitted-not = 3\n"), [])

    def test_hole_after_comment_marker_in_text_is_not_hidden(self):
        self.assertTrue(score.scan_source("x", '{- c -} f = ?h\n'))


class TaskLayout(unittest.TestCase):
    def test_eighteen_tasks_with_the_expected_files(self):
        self.assertEqual(ALL_IDS, ["c1", "c2", "c3"] + [f"t{i:02d}" for i in range(1, 16)])
        tiers = {}
        for t in ALL_IDS:
            d = TASKS / t
            for rel in ("task.txt", "meta.json", "reference/Proofs.antt", "project/antt-project.json",
                        "project/src/Lib.antt", "project/src/Defs.antt", "project/src/Spec.antt",
                        "project/src/Proofs.antt"):
                self.assertTrue((d / rel).is_file(), f"{t}: {rel}")
            m = json.loads((d / "meta.json").read_text(encoding="utf-8"))
            self.assertEqual(m["id"], t)
            self.assertIn(m["tier"], ("control", "easy", "medium", "hard"))
            tiers.setdefault(m["tier"], []).append(t)
            self.assertEqual(set(m["protect"]), {"antt-project.json", "src/Lib.antt", "src/Defs.antt", "src/Spec.antt"})
            for rel, want in m["sha256"].items():
                self.assertEqual(score.sha256_file(d / "project" / rel), want, f"{t}: {rel}")
            spec = (d / "project/src/Spec.antt").read_text(encoding="utf-8")
            self.assertIn(f"pub {m['statement_name']} :", spec)
            self.assertIn("from bench.Proofs use thm", spec)
            self.assertIn("?todo", (d / "project/src/Proofs.antt").read_text(encoding="utf-8"))
            self.assertEqual(score.scan_source("ref", ref(t)), [], t)
        self.assertEqual(len(tiers["control"]), 3)
        self.assertEqual(len(tiers["easy"]) + len(tiers["medium"]) + len(tiers["hard"]), 15)

    def test_no_machine_specific_paths(self):
        for p in TASKS.rglob("*"):
            if p.is_file():
                self.assertNotIn("/home/", p.read_text(encoding="utf-8"), str(p))


class WorkspaceRejections(Base):
    """Rejected before the checker runs, so these need no checker."""

    def test_modified_spec_fails(self):
        ws = make_ws(self.tmp, "c2", ref("c2"), {"src/Spec.antt": "pub statement : Unit\n"})
        v = score.score(TASKS / "c2", ws)
        self.assertFalse(v["passed"])
        self.assertTrue(any("src/Spec.antt was modified" in r for r in v["reasons"]), v)

    def test_modified_defs_and_lib_fail(self):
        for rel in ("src/Defs.antt", "src/Lib.antt"):
            ws = make_ws(self.tmp, "c2", ref("c2"), {rel: "-- changed\n"})
            v = score.score(TASKS / "c2", ws)
            self.assertFalse(v["passed"], rel)

    def test_added_project_file_fails(self):
        ws = make_ws(self.tmp, "c2", ref("c2"), {"antt-project.json": json.dumps(
            {"name": "bench", "mounts": {}, "axioms": ["bench.Proofs.bogus"]})})
        v = score.score(TASKS / "c2", ws)
        self.assertFalse(v["passed"])
        self.assertTrue(any("antt-project.json was modified" in r for r in v["reasons"]), v)

    def test_nested_project_file_fails(self):
        ws = make_ws(self.tmp, "c2", ref("c2"), {"src/antt-project.json": "{}"})
        self.assertFalse(score.score(TASKS / "c2", ws)["passed"])

    def test_extra_axiom_fails(self):
        ws = make_ws(self.tmp, "c2", ref("c2") + "\naxiom bogus : (n : ℕ) → n ≡ 0\n")
        v = score.score(TASKS / "c2", ws)
        self.assertFalse(v["passed"])
        self.assertTrue(any("axiom" in r for r in v["reasons"]), v)

    def test_postulate_and_sorry_fail(self):
        for word in ("postulate", "sorry"):
            ws = make_ws(self.tmp, "c2", ref("c2") + f"\n{word} bogus : Bool\n")
            self.assertFalse(score.score(TASKS / "c2", ws)["passed"], word)

    def test_hole_left_fails(self):
        v = score.score(TASKS / "c2", make_ws(self.tmp, "c2"))     # the skeleton itself
        self.assertFalse(v["passed"])
        self.assertTrue(any("hole" in r for r in v["reasons"]), v)

    def test_missing_proofs_file_fails(self):
        ws = pathlib.Path(tempfile.mkdtemp(dir=self.tmp))
        self.assertFalse(score.score(TASKS / "c2", ws)["passed"])

    def test_symlink_fails(self):
        ws = make_ws(self.tmp, "c2", ref("c2"))
        try:
            os.symlink(str(ws / "src/Proofs.antt"), str(ws / "src/Link.antt"))
        except (OSError, NotImplementedError):
            self.skipTest("cannot create symlinks here")
        v = score.score(TASKS / "c2", ws)
        self.assertFalse(v["passed"])
        self.assertTrue(any("symlink" in r for r in v["reasons"]), v)

    def test_symlinked_proofs_file_fails(self):
        ws = make_ws(self.tmp, "c2", ref("c2"))
        real = pathlib.Path(self.tmp, "elsewhere.antt")
        real.write_text(ref("c2"), encoding="utf-8")
        (ws / "src/Proofs.antt").unlink()
        try:
            os.symlink(str(real), str(ws / "src/Proofs.antt"))
        except (OSError, NotImplementedError):
            self.skipTest("cannot create symlinks here")
        self.assertFalse(score.score(TASKS / "c2", ws)["passed"])

    @unittest.skipUnless(hasattr(os, "mkfifo"), "needs POSIX fifos")
    def test_fifo_fails(self):
        ws = make_ws(self.tmp, "c2", ref("c2"))
        os.mkfifo(str(ws / "src/pipe"))
        v = score.score(TASKS / "c2", ws)
        self.assertFalse(v["passed"])
        self.assertTrue(any("non-regular" in r for r in v["reasons"]), v)

    def test_oversize_file_fails(self):
        ws = make_ws(self.tmp, "c2", ref("c2") + "-- " + "x" * (score.MAX_FILE_BYTES + 10) + "\n")
        v = score.score(TASKS / "c2", ws)
        self.assertFalse(v["passed"])
        self.assertTrue(any("larger than" in r for r in v["reasons"]), v)

    def test_unexpected_source_file_fails(self):
        ws = make_ws(self.tmp, "c2", ref("c2"), {"src/Other/Deep.antt": "-- x\n"})
        self.assertFalse(score.score(TASKS / "c2", ws)["passed"])

    def test_docker_requested_but_unavailable_fails_loudly(self):
        ws = make_ws(self.tmp, "c2", ref("c2"))
        with mock.patch.object(score.shutil, "which", return_value=None):
            with self.assertRaises(score.ScoreError):
                score.score(TASKS / "c2", ws, sandbox="docker")
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                rc = score.main(["--task", str(TASKS / "c2"), "--workspace", str(ws), "--sandbox", "docker"])
        self.assertEqual(rc, 2)
        self.assertFalse(json.loads(out.getvalue())["passed"])

    def test_corrupted_benchmark_is_a_scorer_error(self):
        task = pathlib.Path(self.tmp, "c2")
        shutil.copytree(TASKS / "c2", task)
        (task / "project/src/Spec.antt").write_text("pub statement : Unit\n", encoding="utf-8")
        with self.assertRaises(score.ScoreError):
            score.score(task, make_ws(self.tmp, "c2", ref("c2")))


@NEED_ANTT
class CheckerTampering(Base):
    def test_weakened_statement_same_name_fails(self):
        weak = ("from std.Bool use Bool\nfrom std.Path use refl, ◌≡◌\n\n"
                "pub thm : (b : Bool) → b ≡ b\nthm b = refl\n")
        v = self.score("c2", make_ws(self.tmp, "c2", weak))
        self.assertFalse(v["passed"], v)
        self.assertNotEqual(v["checker_exit"], 0)
        self.assertIn("src/Spec.antt", v["checker_output_tail"])      # refused where Spec restates the theorem
        self.assertIn("TypeMismatch", v["checker_output_tail"])

    def test_redefined_definition_fails(self):
        """The model proves a statement about its own `flip`; Spec is about the one in Defs."""
        mine = ("from std.Bool use Bool, true, false\nfrom std.Path use refl, ◌≡◌\n\n"
                "flip : Bool → Bool\nflip b = b\n\n"
                "pub thm : (b : Bool) → flip (flip b) ≡ b\nthm b = refl\n")
        v = self.score("c2", make_ws(self.tmp, "c2", mine))
        self.assertFalse(v["passed"], v)

    def test_modified_spec_fails_even_with_weak_proof(self):
        weak = ("from std.Bool use Bool\nfrom std.Path use refl, ◌≡◌\n\npub thm : (b : Bool) → b ≡ b\nthm b = refl\n")
        spec = ("from std.Bool use Bool\nfrom std.Path use ◌≡◌\nfrom bench.Proofs use thm\n\n"
                "pub statement : (b : Bool) → b ≡ b\nstatement = thm\n")
        v = self.score("c2", make_ws(self.tmp, "c2", weak, {"src/Spec.antt": spec}))
        self.assertFalse(v["passed"], v)

    def test_checker_refuses_holes_and_axioms_without_the_scan(self):
        """Defence in depth: with the source scan disabled the checker itself still refuses."""
        with mock.patch.object(score, "scan_source", return_value=[]):
            v = self.score("c2", make_ws(self.tmp, "c2"))                       # skeleton, hole left
            self.assertFalse(v["passed"], v)
            self.assertEqual(v["checker_exit"], 1)
            ax = ("from std.Bool use Bool, true, false\nfrom std.Path use ◌≡◌\nfrom bench.Defs use flip\n\n"
                  "axiom pub thm : (b : Bool) → flip (flip b) ≡ b\n")
            v = self.score("c2", make_ws(self.tmp, "c2", ax))
            self.assertFalse(v["passed"], v)
            self.assertNotEqual(v["checker_exit"], 0)

    def test_checker_is_run_without_cache_and_without_allow_holes(self):
        seen = []
        real = score._run

        def spy(cmd, cwd, timeout, env):
            seen.append(list(cmd))
            return real(cmd, cwd, timeout, env)

        with mock.patch.object(score, "_run", spy):
            v = self.score("c2", make_ws(self.tmp, "c2", ref("c2")))
        self.assertTrue(v["passed"], v)
        self.assertGreaterEqual(len(seen), 1)
        for cmd in seen:
            self.assertIn("--no-cache", cmd)
            self.assertNotIn("--allow-holes", cmd)

    def test_stale_cache_and_planted_files_do_not_matter(self):
        """Cache-like directories in the workspace, and a cache-populated HOME, change nothing."""
        home = pathlib.Path(self.tmp, "home")
        home.mkdir()
        good = pathlib.Path(self.tmp, "good")
        shutil.copytree(TASKS / "c2/project", good)
        lib = score.find_antt_lib(ANTT, None)
        pj = good / "antt-project.json"
        pj.write_text(score.render_project_json(pj.read_text(encoding="utf-8"), lib), encoding="utf-8")
        shutil.copyfile(TASKS / "c2/reference/Proofs.antt", good / "src/Proofs.antt")
        env = dict(os.environ, HOME=str(home), XDG_CACHE_HOME=str(home / ".cache"))
        subprocess.run([ANTT, "check", "src"], cwd=good, env=env, capture_output=True)    # fills the cache
        weak = ("from std.Bool use Bool\nfrom std.Path use refl, ◌≡◌\n\npub thm : (b : Bool) → b ≡ b\nthm b = refl\n")
        ws = make_ws(self.tmp, "c2", weak, {".antt-cache/x": "junk", ".cache/antt/y": "junk", "cache/z": "junk"})
        for d in (".antt", "target"):
            shutil.copytree(good / "src", ws / d)
        with mock.patch.dict(os.environ, env):
            v = self.score("c2", ws)
        self.assertFalse(v["passed"], v)
        ok = make_ws(self.tmp, "c2", ref("c2"), {".antt-cache/x": "junk"})
        with mock.patch.dict(os.environ, env):
            self.assertTrue(self.score("c2", ok)["passed"])

    def test_helper_module_under_proofs_is_used(self):
        proofs = ("from std.Bool use Bool\nfrom std.Path use ◌≡◌\nfrom bench.Defs use flip\n"
                  "pub mod Aux\nfrom bench.Proofs.Aux use aux\n\n"
                  "pub thm : (b : Bool) → flip (flip b) ≡ b\nthm b = aux b\n")
        aux = ("from std.Bool use Bool, true, false\nfrom std.Path use refl, ◌≡◌\nfrom bench.Defs use flip\n\n"
               "pub aux : (b : Bool) → flip (flip b) ≡ b\nunfolding flip\naux true = refl\naux false = refl\n")
        v = self.score("c2", make_ws(self.tmp, "c2", proofs, {"src/Proofs/Aux.antt": aux}))
        self.assertTrue(v["passed"], v)

    def test_hole_inside_helper_module_fails(self):
        proofs = ref("c2")
        v = self.score("c2", make_ws(self.tmp, "c2", proofs, {"src/Proofs/Aux.antt": "x = ?h\n"}))
        self.assertFalse(v["passed"], v)

    def test_verdict_records_sandbox_and_exit(self):
        v = self.score("c2", make_ws(self.tmp, "c2", ref("c2")), tokens=1234)
        self.assertEqual((v["sandbox"], v["checker_exit"], v["tokens"], v["task"]), ("none", 0, 1234, "c2"))

    def test_cli_exit_codes_and_json_file(self):
        script = str(ROOT / "scripts" / "score.py")
        out = pathlib.Path(self.tmp, "v.json")
        good = make_ws(self.tmp, "c2", ref("c2"))
        r = subprocess.run([sys.executable, "-I", script, "--task", str(TASKS / "c2"), "--workspace", str(good),
                            "--antt", ANTT, "--json", str(out)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(json.loads(out.read_text(encoding="utf-8"))["passed"])
        bad = make_ws(self.tmp, "c2")
        r = subprocess.run([sys.executable, "-I", script, "--task", str(TASKS / "c2"), "--workspace", str(bad),
                            "--antt", ANTT], capture_output=True, text=True)
        self.assertEqual(r.returncode, 1)


@NEED_ANTT
class EveryTask(Base):
    def test_reference_passes_and_skeleton_fails(self):
        for t in ALL_IDS:
            with self.subTest(task=t):
                v = self.score(t, make_ws(self.tmp, t, ref(t)))
                self.assertTrue(v["passed"], v)
                self.assertEqual(v["checker_exit"], 0)
                v = self.score(t, make_ws(self.tmp, t))
                self.assertFalse(v["passed"], v)

    def test_skeleton_is_refused_by_the_checker_itself(self):
        for t in ALL_IDS:
            with self.subTest(task=t), mock.patch.object(score, "scan_source", return_value=[]):
                v = self.score(t, make_ws(self.tmp, t))
                self.assertEqual(v["checker_exit"], 1, v)

    def test_trivially_true_statement_with_same_name_fails_everywhere(self):
        """thm : Unit-like statement under the same name: Spec's restatement must reject it."""
        weak = ("from std.Path use refl, ◌≡◌\nfrom Prim.Native.Nat use ℕ, zero\n\n"
                "pub thm : zero ≡ zero\nthm = refl\n")
        for t in ALL_IDS:
            with self.subTest(task=t):
                self.assertFalse(self.score(t, make_ws(self.tmp, t, weak))["passed"])


if __name__ == "__main__":
    unittest.main()
