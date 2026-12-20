## Common mistakes (each pair was run through the checker)

In each block a `-` line is wrong and a `+` line is its fix; unmarked lines are shared. A `from` line shown replaces the usual import from that module. `quad`, `notb` are shut functions from another module.

1. `refl` is imported like any name.
```diff
- from std.Path use ◌≡◌
+ from std.Path use refl, ◌≡◌
notb-true : notb true ≡ false
unfolding notb
notb-true = refl
```
Checker: `ConstructorOfWrongType: bring in the refl of paths with a use line`

2. So is the operator `◌≡◌` (and `sym`, `◌∷◌`). Lean's `rfl` does not exist.
```diff
- from std.Path use refl
+ from std.Path use refl, ◌≡◌
quad-one : quad 1 ≡ 4
unfolding quad
quad-one = refl
```
Checker: `Scope: ≡ is not in scope ... add from std.Path use ◌≡◌`

3. `unfolding` is its own line under the signature, never inside the body.
```diff
quad-one : quad 1 ≡ 4
- quad-one = unfolding quad refl
+ unfolding quad
+ quad-one = refl
```
Checker: `Parse: expected an expression, found unfolding`

4. A shut function does not compute without that line.
```diff
quad-one : quad 1 ≡ 4
+ unfolding quad
quad-one = refl
```
Checker: `TypeMismatch: write the line unfolding quad under the signature`

5. `elim` cases are separated by `|`, not `,` or `;`.
```diff
pred2 : ℕ → ℕ
- pred2 = elim [ zero ↦ 0, suc n ↦ n ]
+ pred2 = elim [ zero ↦ 0 | suc n ↦ n ]
```
Checker: `Parse: the cases are separated by |, not ,`

6. No `lemma`, `theorem`, `def` or `:=`: a signature, then clauses.
```diff
- lemma add-zero : (n : ℕ) → n + 0 ≡ n := omega
+ add-zero : (n : ℕ) → n + 0 ≡ n
+ add-zero n = omega
```
Checker: `Parse: this is neither a signature f : A nor a definition f ... = e: no : right after lemma`

7. A tactic stands alone. Do not follow it with a hole.
```diff
add-zero : (n : ℕ) → n + 0 ≡ n
- add-zero n = {! omega !} ?todo
+ add-zero n = omega
```
Checker: `CannotInfer: bind it with a typed let x : T = omega in ...`

8. `rw` and `simp` take proofs, not the statement you want.
```diff
add-zero : (n : ℕ) → n + 0 ≡ n
add-zero n = omega
twice-zero : (n : ℕ) → n + 0 + 0 ≡ n
- twice-zero n = rw (n + 0 ≡ n) refl
+ twice-zero n = rw (add-zero n, add-zero n) refl
```
Checker: `RewriteNeedsPath: rw needs a homogeneous path e : a ≡ b ... this has type Type 0`

9. A constructor used in a pattern must be imported (`suc`, `zero`, `none`).
```diff
- from Prim.Native.Nat use ℕ, zero
+ from Prim.Native.Nat use ℕ, zero, suc
pred2 : ℕ → ℕ
pred2 zero = 0
pred2 (suc n) = n
```
Checker: `Scope: suc is applied to arguments in a pattern, but no constructor suc is in scope`
