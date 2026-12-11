# Packet B: how the result moves with the asset's size

Research for counsel review, not legal advice.

Each row is an engine output on the synthetic year (run 2026-11-25). The scenarios are the base `asset_sized` (150,000 a year of asset income) and `asset_sized_pipeline` (350,000), each at 0.75, 1.0 and 1.5 times that income, set in `rehearsal/synthetic/scenarios.json` with `sensitivity_of`. The sizes are fixed multiples, never picked to make arm B win. The asset income is an ASSUMPTION (counsel-queue.md Q11, Q17); no market yield was read for it. "B minus A" is the engine's score of the version against doing nothing, in dollars a year: positive means the structure beats doing nothing.

Versions: `flat` (the founder as trustee, grantor trust), `steward_r2` (independent distribution trustee, non-grantor), `steward_r2_pipeline` (the same with 2 percent of the trust's distribution to the Foundation, the founder's pick of 2026-12-02 replacing a 10 percent placeholder; rows for this version re-run 2026-12-09).

| scenario id | version | asset net income | B minus A | B minus A, stewarded |
|---|---|---|---|---|
| asset_sized | flat | 150,000 | -4,275 | -4,275 |
| asset_sized | steward_r2 | 150,000 | +13 | +13 |
| asset_sized | steward_r2_pipeline | 150,000 | -2,178 | +822 |
| asset_sized_pipeline | flat | 350,000 | -4,167 | -4,167 |
| asset_sized_pipeline | steward_r2 | 350,000 | +17,205 | +17,205 |
| asset_sized_pipeline | steward_r2_pipeline | 350,000 | +12,744 | +19,744 |
| asset_sized_x075 | flat | 112,500 | -4,531 | -4,531 |
| asset_sized_x075 | steward_r2 | 112,500 | -2,355 | -2,355 |
| asset_sized_x075 | steward_r2_pipeline | 112,500 | -3,999 | -1,749 |
| asset_sized_x100 | flat | 150,000 | -4,275 | -4,275 |
| asset_sized_x100 | steward_r2 | 150,000 | +13 | +13 |
| asset_sized_x100 | steward_r2_pipeline | 150,000 | -2,178 | +822 |
| asset_sized_x150 | flat | 225,000 | -4,167 | -4,167 |
| asset_sized_x150 | steward_r2 | 225,000 | +6,133 | +6,133 |
| asset_sized_x150 | steward_r2_pipeline | 225,000 | +2,936 | +7,436 |
| asset_sized_pipeline_x075 | flat | 262,500 | -4,167 | -4,167 |
| asset_sized_pipeline_x075 | steward_r2 | 262,500 | +9,609 | +9,609 |
| asset_sized_pipeline_x075 | steward_r2_pipeline | 262,500 | +5,879 | +11,129 |
| asset_sized_pipeline_x100 | flat | 350,000 | -4,167 | -4,167 |
| asset_sized_pipeline_x100 | steward_r2 | 350,000 | +17,205 | +17,205 |
| asset_sized_pipeline_x100 | steward_r2_pipeline | 350,000 | +12,744 | +19,744 |
| asset_sized_pipeline_x150 | flat | 525,000 | -4,167 | -4,167 |
| asset_sized_pipeline_x150 | steward_r2 | 525,000 | +17,248 | +17,248 |
| asset_sized_pipeline_x150 | steward_r2_pipeline | 525,000 | +10,942 | +21,442 |

"B minus A, stewarded" adds back the money the family steward still directs at the Foundation (`stewarded_vs_A` = the family-only score plus `to_foundation`). It is a view, never a goal: no check or move is tuned to raise it, and the family-only column is unchanged. It differs from the first only for the Foundation share version.

What the table shows: `steward_r2` is about even at 150,000 a year of asset income (+13) and positive above it; the 2 percent Foundation share version is negative at 112,500 and 150,000 on the family-only score and positive from 225,000 up; `flat` stays negative at every size. The base break-evens are 170,300 for route R2 with an unrelated individual and 206,100 with the 2 percent Foundation share (the 10 percent placeholder had none up to 1,000,000); MEMO.md carries the same figures.

## Realistic case

The founder left the pick to his assistant (2026-12-09), who named the unscaled size in each family because the scenario was built at it, not because of its row. Basis: US apartment cap rates "averaged 5.79%" in Q2 2026 (CRE Daily, from RealPage and MSCI), so 150,000 a year of net income prices at about 2.6 million and 350,000 at about 6.0 million. Both sizes are synthetic.

- Realistic case (asset_sized): asset_sized_x100, cap rate 5.79% https://www.credaily.com/briefs/us-apartment-cap-rates-reach-11-year-high-in-q2-2026/ (read 2026-12-09)
- Realistic case (asset_sized_pipeline): asset_sized_pipeline_x100, same basis https://www.credaily.com/briefs/us-apartment-cap-rates-reach-11-year-high-in-q2-2026/ (read 2026-12-09)
