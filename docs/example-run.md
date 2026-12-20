# One real run

This is an actual passing attempt, copied from a transcript: `qwen3.5:9b` with the AnTT guide, task `t03`, third
attempt. Of the three attempts on this task, two passed and one ran out of turns. Checker output is trimmed.

**Statement** (protected, the model cannot change it):

```
pub statement : (f : ℕ → ℕ) (d : ℕ) (o : Opt) → getOr (f d) (mapOpt f o) ≡ f (getOr d o)
```

`getOr` and `mapOpt` are small functions on an optional number (`none` or `some x`). The model starts from a
skeleton whose proof is the hole `?todo`.

| Turn | Tool | What happened |
|---|---|---|
| 1 | `read_file` | reads `src/Proofs.antt` (the skeleton) |
| 2 | `read_file` | reads `src/Defs.antt` to see how `getOr` and `mapOpt` are defined |
| 3 | `write_file` | writes `thm f d o = unfolding getOr mapOpt ?todo` (wrong shape) |
| 4 | `check` | exit 1 |
| 5 | `write_file` | moves `unfolding` to its own line and splits the cases, but leaves both case bodies as holes |
| 6 | `check` | exit 1 |
| 7 | `write_file` | fills both cases with `refl` and imports it: `from std.Path use ◌≡◌, refl` |
| 8 | `check` | **exit 0** |
| 9 | `read_file` | re-reads the file |
| 10 | `finish` | the loop runs the checker again and the spec hashes match, so it accepts |

The final proof:

```
from Prim.Native.Nat use ℕ
from std.Path use ◌≡◌, refl
from bench.Defs use Opt, none, some, getOr, mapOpt

pub thm : (f : ℕ → ℕ) (d : ℕ) (o : Opt) → getOr (f d) (mapOpt f o) ≡ f (getOr d o)
unfolding getOr mapOpt
thm f d none = refl
thm f d (some x) = refl
```

Note what the checker did here. Each failure told the model what was wrong, and it used that. That is the case
where the loop works as designed. In most attempts in our runs the model did not manage this and used up its turns
(see [results](results.md)).
