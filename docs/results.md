# Results

A first look at how small, free, local models do on AnTT proof tasks with this loop. It is not a ranking of models.

## Setup

- Hardware: one RTX 3050 (8 GB). Models served by Ollama, thinking switched off, context 16384, 15 turns per attempt.
- Tasks: 18 (`benchmark/tasks/`): 3 controls (`c1`-`c3`), 4 easy (`t01`-`t04`), 7 medium, 4 hard. The tiers are our
  estimates, not measured difficulty.
- Attempts: 3 per task per run (54 per run). Attempts whose prompt reached 90% of the context window are marked INVALID
  and left out of the denominators.
- Scoring: every finished attempt was re-scored by `scripts/rescore.py` inside the Docker sandbox (no network,
  read-only root). The re-score agreed with the original verdict on all 270 attempts across the five runs below.
- Intervals are 95% Wilson intervals.

## Full runs

![Pass rates](img/results.svg)

| Model | Prompt | Passed / valid | Invalid |
|---|---|---|---|
| qwen3.5:9b | pack | 6 / 53 | 1 |
| qwen3.5:9b | pack + mistakes sheet | 11 / 52 | 2 |
| qwen3.5:9b | one-line prompt | 0 / 54 | 0 |
| qwen3.5:4b | pack | 1 / 46 | 8 |
| qwen3.5:4b | one-line prompt | 0 / 52 | 2 |

The 4B pack run lost 13 attempts to server errors (`llm_failed`) even with retries, so its numbers are the least reliable.

## The mistakes sheet

`benchmark/prompts/mistakes.md` lists nine common errors with fixes. It was written from failures on only `c1`-`c3` and
`t01`-`t05`. `t06`-`t15` were kept out of it, so they are the fair test of whether it generalizes.

| qwen3.5:9b | pack | pack + sheet |
|---|---|---|
| `c1`-`c3`, `t01`-`t05` (tasks the sheet was built from) | 6 / 24 | 11 / 24 |
| `t06`-`t15` (unseen) | 0 passes | 0 passes (0 / 28 valid) |

On the tasks it was built from the sheet raised passes, though the two intervals overlap (roughly 12-45% against
28-65%). On unseen theorems it did nothing measurable. We do not claim it generalizes.

## Other runs

Screening (`c1`-`c3`, `t01`-`t04`, 2 attempts each, pack): qwen3.5:9b 0/14, qwen3.5:4b 3/14, qwen3:8b 0/14,
gemma4:12b 3/11 valid (slow, with timeouts and server errors; 3 attempts never ran). `qwen2.5-coder:7b` was dropped
after it did not engage with the tools.

## What the numbers say

- The pack is what lets the 9B model pass anything: 6 / 53 with it, 0 / 54 without.
- Every pass was on a control or an easy theorem. No model solved a medium or hard one, in any run.
- Typical failures seen in transcripts: repeating the same wrong line despite the checker's hint, or having the right
  idea but misusing `rw` or leaving out `unfolding`.
- Samples are small and the intervals wide. Different hardware, settings or models could give different results.

## Not tested

The Rattle compiler (`.rt` programs), servers other than Ollama, larger models, and any hosted model.
