# Security-constrained DC-OPF

`opf.solve_scopf` finds the cheapest dispatch that survives every single branch or generator
outage without a post-contingency overload — the **preventive** form of security-constrained OPF:
one dispatch has to hold for every contingency, with no corrective action after the fact. It is
built from two things this package already has: the [DC-OPF](opf.md) LP builder, and the
[N-1 screen](n1.md), under exactly the same DC model, the same LODF/PTDF estimates, the same
slack-absorbs-the-loss rule for a lost unit and the same ratings — or, with `corrective`, the
cheapest dispatch from which every outage can be *corrected*. The decision record is
[ADR-016](../design/decisions.md).

| Entry point | Returns |
| --- | --- |
| `opf.solve_scopf(net, options=None)` | `ScopfDcResult` |
| `opf.scopf_dc(arr, cost_coeffs, options, pwl_costs=None)` | `ScopfSolution` (positional) |
| `opf.scopf.security_rows(arr, ptdf, lodf, contingencies)` | `SecurityRows` for `dc_opf` |
| `jobs.run(SolveRequest(kind="opf.scopf", ...))` | `ScopfDcResult` |

Runnable script: [`14_scopf.py`](../examples/index.md#14-security-constrained-opf).

## Formulation

The base-case problem is `dc_opf` unchanged: one balance row, one PTDF flow-limit row per
branch, generator bounds, polynomial or piecewise-linear costs. A contingency adds rows of the
same shape with post-outage sensitivities. For a monitored branch \(l\) under a branch outage
\(k\), the post-contingency flow is

\[
\text{flow}^{(k)}_l = \text{flow}_l + \text{LODF}[l, k] \cdot \text{flow}_k ,
\]

and under a generator outage \(g\) — the slack bus making up the lost output, the PTDF's slack
column being zero —

\[
\text{flow}^{(g)}_l = \text{flow}_l - \text{PTDF}[l, \text{bus}(g)] \cdot p_g .
\]

Both are linear in the dispatch, so each (outage, monitored branch) pair is one extra LP row,
\(-\text{rating}^{\text{e}}_l \le \text{flow}^{(c)}_l \le \text{rating}^{\text{e}}_l\), with the same
fixed-term folding as a base-case flow row; \(\text{rating}^{\text{e}}_l\) is the branch's
[emergency rating](n1.md#emergency-ratings) where one is set, else its normal rating, while the
base-case rows keep the normal rating. `opf.dc_opf.SecurityRows` is that block, and `dc_opf(..., security=...)`
adds it after the base-case rows and prices it into `OpfDuals.security`; with `security=None`,
every other caller's LP is byte-for-byte what it was.

## Constraint generation

Every pair at once would be \(n_\text{outages} \times n_\text{branch}\) dense rows — about 170 000
on case300 — nearly all of them slack at the optimum. So `scopf_dc` generates them lazily, with
the N-1 screen as the oracle:

1. Solve the OPF with the rows added so far (none, the first time).
2. Screen that dispatch — `contingency.n1.screen_n1_dispatch`, the N-1 screen over a
   caller-supplied dispatch instead of the network's declared one.
3. For every (outage, branch) pair the screen flags that is not yet constrained, add a row.
4. If nothing new was flagged, stop; otherwise go to 1.

```mermaid
flowchart LR
    S["dc_opf<br/>+ security rows"] --> D["dispatch"]
    D --> N["screen_n1_dispatch<br/>(LODF / PTDF)"]
    N -->|new flagged pairs| R["security_rows:<br/>add one row per pair"]
    R --> S
    N -->|nothing new| C["contingency.n1 on the<br/>dispatched network"]
    C --> OK["ScopfDcResult<br/>secure, security_cost"]
```

Because the DC model is linear, a row added for a pair makes that pair feasible *exactly* in the
next solve — the screen's estimate and the LP's row are the same linear function — so each round
either terminates or adds at least one new row from a finite set: the loop converges, in practice
in two to four solves. `ScopfOptions.max_iterations` (default 25) is the guard; hitting it returns
`status == "IterationLimit"` with the last dispatch, which is *not* claimed secure.

The result is then confirmed the honest way. `solve_scopf` writes the dispatch into a deep copy
of the network and runs the real [`contingency.n1`](n1.md) on it — every flagged outage
DC-re-solved — and reports that `N1Result` as `ScopfDcResult.n1` with its verdict as `secure`.
On a secure result the N-1 flags nothing at all.

## Infeasibility is a finding

`status == "Infeasible"` means **no preventive dispatch survives every contingency at these
ratings** — most often a branch whose outage leaves a load with a single path rated below that
load, which no generator can do anything about. The LP has no dispatch to report; `message` names
the solve that failed, and `base_objective_cost` still carries the plain OPF's cost. Through the
jobs API this is the structured `INFEASIBLE_LP` failure, like an infeasible `opf.dc`. The test
suite's own 1 MVA-floor ratings make every bundled fixture but case14 infeasible this way; the
bundled [`derived/case14_rated`](n1.md#rating-data) (30 MVA floor) is secured at a cost.

## Corrective redispatch

`ScopfOptions(corrective=True)` ([ADR-021](../design/decisions.md)) lets the dispatch *change*
after a contingency. The preventive formulation asks one dispatch to hold every post-contingency
flow inside its limit; the corrective one asks two things of every contingency \(c\):

- the **immediate** flow — the base dispatch with the outage applied, the slack making up a lost
  unit — fits the [emergency rating](n1.md#emergency-ratings), as above;
- a **corrected** dispatch \(p^c\) exists, each unit within its `ramp_up_mw` / `ramp_down_mw`
  of the base dispatch (`None` = unlimited), the lost unit at zero, the load served with no slack
  pickup, under which every flow fits the **normal** rating.

The corrected dispatch is a second column block per contingency in the same LP
(`opf.dc_opf.CorrectiveRows`): its own balance row, its corrected flow rows and its ramp-coupling
rows to the base dispatch. It carries no cost — the objective is still the base dispatch's — so
what is minimised is the cost of a base dispatch from which every contingency can be corrected.
The loop generates the corrected rows the same way as the immediate ones: a second screen holds
each outage's flows to the normal rating, against the corrected dispatch where the outage already
has one and the base dispatch where it does not, and every newly flagged pair becomes a corrected
row (and a block, for an outage that had none).

Three answers for one network bracket each other, and the test suite's triangle checks all three
by hand: preventive at the normal rating (the immediate flow must already fit it) is the dearest;
preventive at the emergency rating alone is the cheapest, and promises nothing about getting back
under the normal rating; corrective sits between them. Without an emergency rating the corrective
answer *is* the preventive one, because the immediate flow already has to fit the normal rating.

HiGHS's QP solver does not survive the corrective column blocks (the "Solve error" [ADR-017](../design/decisions.md)
met on the commitment MIP), so with `corrective` a quadratic cost is linearised into
`ScopfOptions.quadratic_segments` (default 16) equal-width convex chords between `p_min_mw` and
`p_max_mw` and the problem is solved as an LP; the reported costs are chord costs, an over-estimate
of the quadratic ones by the chord error (under 0.1 % on case14 at 16 chords). The preventive path
keeps the exact QP.

The prices follow: a corrected balance row's dual joins the energy term (a marginal MW of load
has to be served after each corrected contingency too) and a binding corrected flow row's dual
the congestion term, so an LMP can carry the cost of a corrective ramp that binds —
`lmp_decomposition(duals, ptdf, security, corrective)`.

### Load shedding as a corrective action

`ScopfOptions(corrective=True, load_shed_cost=VOLL)` ([ADR-033](../design/decisions.md)) lets a
corrected state also leave fixed load unserved, at `VOLL` $/MWh. Each corrective block gains one
shed column per bus, \(0 \le s_i \le\) that bus's fixed load, entering the block's balance as an
injection and its corrected flow rows through the same post-contingency sensitivity; the
objective pays `VOLL · Σ s`. Nothing changes for the immediate flow, which is still held to the
emergency rating by the preventive rows — shedding is something the operator does *after* the
outage, like the redispatch. So an outage no redispatch can cover within the ramps — a lost unit
larger than the others' combined ramp-up, a corridor that cannot be relieved from where the
units are — stops making the problem infeasible and gets a price instead; where the redispatch
suffices nothing is shed, since any positive `VOLL` costs more than a redispatch that is free.

The price is not probability-weighted: every corrected state is charged as if its outage
happened, so `shed_cost` (`VOLL ×` the total MW shed over all corrected states) is a measure of
exposure, not an expected cost — compare it across designs, not with the base cost. The LP
does trade it against the base dispatch, though: a MW of base cost that removes a MW of
shedding is bought whenever it costs less than `VOLL`, and the test suite's triangle shows the
trade going the other way at a `VOLL` below the units' cost gap. Every correction's
`shed` rows (bus and MW) and `shed_mw` are reported, and the confirming DC re-solve of each
corrected state takes the shed load off its bus before checking the loadings:

```python
net = cases.load("derived/case14_rated")
for br in net.branches:
    if br.rating_mva is not None:
        br.rating_mva *= 0.9  # a tighter grid ...
        br.rating_emergency_mva = 1.4 * br.rating_mva  # ... with short-term headroom
for g in net.generators:
    g.ramp_up_mw = g.ramp_down_mw = 10.0  # and slow units

print(opf.solve_scopf(net, opf.ScopfOptions(corrective=True)).status)
shed = opf.solve_scopf(net, opf.ScopfOptions(corrective=True, load_shed_cost=5000.0))
print(shed.status, f"{shed.objective_cost:.2f} $/h base, {shed.shed_cost:.2f} $/h of shedding")
for c in shed.corrections:
    if c.shed:
        print(f"{c.outage_id}: {c.shed_mw:.2f} MW shed at", [(s.bus, round(s.shed_mw, 2)) for s in c.shed])
```

```text
Infeasible
Optimal 8624.27 $/h base, 183435.68 $/h of shedding
branch-12: 0.27 MW shed at [('bus-13', 0.27)]
gen-3: 18.54 MW shed at [('bus-3', 18.54)]
gen-4: 17.87 MW shed at [('bus-9', 17.87)]
```

With 10 MW ramps the other units cannot pick up a lost 40 MW unit, so the two generator
outages shed what the ramps leave; the one branch outage that needed it sheds a fraction of a
MW at the far end of the corridor.

### Corrective pairs

`ScopfOptions(corrective=True, branch_pairs=True, corrective_pairs=True)`
([ADR-034](../design/decisions.md)) gives a branch pair the same corrective block a single outage
gets: the immediate flow stays at the emergency rating (the preventive pair rows), and every pair
whose flow breaches the *normal* rating gets a corrected dispatch, within the ramps, that brings it
back. The corrected flow of a pair is `f_l + w_i·f_i + w_j·f_j` of the corrected dispatch with the
generalised-LODF weights, so the row has the usual shape. With `load_shed_cost` a corrected pair
may shed too, which makes an otherwise infeasible pair priced. Such a correction is reported with
`outage_kind="pair"` and both ids in `outage_ids`. Without `corrective_pairs`, pairs are preventive
only, as before.

## N-2 branch pairs

`ScopfOptions(branch_pairs=True)` ([ADR-025](../design/decisions.md)) secures the dispatch
against every **pair** of branch outages as well. The [N-2 screen](n1.md#n-2-branch-pairs) gives
a pair's post-contingency flow in closed form, \(f_l + w_i f_i + w_j f_j\) with the generalised-LODF
weights, and \(f\) is linear in the dispatch — so a flagged (pair, branch) is one more row of
the same shape, with sensitivity \(\text{PTDF}[l] + w_i\,\text{PTDF}[i] + w_j\,\text{PTDF}[j]\).
The loop runs the pair screen on every candidate dispatch next to the single-outage one and
generates rows the same way; pairs are secured preventively, at the emergency rating, and a pair
that disconnects the network is skipped, as the screen skips it, since no dispatch survives it.
The confirmation runs `contingency.n2` on the secure dispatch too (`ScopfDcResult.n2`), and
`secure` requires both verdicts.

On `derived/case14_rated` no dispatch survives every pair at the normal ratings — some pair
leaves a load with a single path rated below it, and the result says `Infeasible`. With a 30 %
emergency rating the N-2-secure dispatch costs $8457/h against $8314/h for N-1 alone and $7643/h
unsecured, found in two solves with 224 rows, 210 of them pair rows; four pair rows bind.

## The oracle

Constraint generation is checked against the whole problem written out: `tests/unit/
test_scopf_vs_dense_lp.py` assembles every single outage, every corrected dispatch block and
every non-islanding branch pair as one dense `scipy.optimize.linprog` LP from the PTDF and LODF
matrices alone, and the four modes above — preventive at the normal and at the emergency rating,
corrective, N-2 — land on the dense LP's objective to \(10^{-7}\) and its dispatch to
\(10^{-4}\) MW on case14_rated with linear costs (the chord linearisation is not in play), and
agree that N-2 at the normal rating is infeasible. The lazily generated rows are a few dozen of
the dense LP's thousands.

## The result

`ScopfDcResult` carries the DC-OPF rows (`generators`, `buses`, `branches` — base-case flows at
the secure dispatch) plus:

- `base_objective_cost`, `objective_cost`, `security_cost` — what the plain OPF cost, what the
  secure dispatch costs, and the difference: the price of being ready for any single outage.
- `constraints` — one `SecurityConstraintResult` per (outage, branch) pair the loop constrained,
  with the signed post-contingency flow at the secure dispatch and the row's `dual`. The pairs
  with a nonzero dual are the contingencies the system is actually paying for.
- `buses[*].congestion` includes the binding post-contingency rows: a binding security row
  prices the buses whose injections load the monitored branch in that contingency, exactly as a
  binding base-case limit does (`lmp_decomposition(duals, ptdf, security)`).
- `iterations`, `n1`, `secure`, and `ac_check` (as `opf.dc`'s, on the secure dispatch); with
  `branch_pairs`, `n2` as well, and pair rows carry `outage_kind = "pair"` with both ids in
  `outage_ids`.
- With `corrective`: `corrections` — one `CorrectiveActionResult` per outage that needed a
  redispatch, with every unit's corrected output and `delta_mw`, that outage's corrected-flow
  rows (`rating_mva` the normal rating) and `confirmed_max_loading`, the largest loading in a
  real DC re-solve with the outage applied and the redispatch in place; `corrected_secure` is
  that confirmation's verdict over every correction, as `secure` is `n1`'s over the immediate
  flows. With `load_shed_cost`, each correction's `shed` (`LoadShedResult` rows: bus, MW) and
  `shed_mw`, and the result's `shed_cost`.

## Using it

```python
from mambo_power import cases, opf

net = cases.load("derived/case14_rated")
result = opf.solve_scopf(net)
print(result.status, result.secure, result.iterations, "solves")
print(f"plain OPF {result.base_objective_cost:.2f} -> secure {result.objective_cost:.2f} $/h")
binding = [c for c in result.constraints if abs(c.dual) > 1e-9]
print(len(result.constraints), "post-contingency rows,", len(binding), "binding:")
for c in binding:
    print(f"  {c.outage_kind} {c.outage_id} out -> {c.branch_id}: {c.post_contingency_flow_mw:.2f}")
```

```text
Optimal True 3 solves
plain OPF 7642.59 -> secure 8651.92 $/h
35 post-contingency rows, 3 binding:
  branch branch-1 out -> branch-2: 85.40
  branch branch-10 out -> branch-15: 34.00
  generator gen-3 out -> branch-6: -30.00
```

The plain OPF serves case14 almost entirely from the cheap slack unit (`gen-1` at 221 MW); the
secure dispatch spreads it over all five units (`gen-1` 85 MW, `gen-3` 82 MW, …), at 13 % more
cost, because with `gen-1` carrying everything the loss of `branch-1` — its main outlet — would
overload `branch-2`. One of the three binding rows is a generator outage: once `gen-3` is
dispatched at 82 MW, losing it would overload `branch-6`, so the dispatch is held where that loss
is survivable too.

## Scope

Single outages and, with `branch_pairs`, [branch pairs](#n-2-branch-pairs); DC; preventive or
[corrective](#corrective-redispatch) (single outages only), with a per-branch
[emergency rating](n1.md#emergency-ratings) for the immediate post-contingency flow and
priced [load shedding](#load-shedding-as-a-corrective-action) in the corrected state. Generator
pairs, a cost on the redispatch itself, probability-weighted contingencies and an AC
formulation are not modelled; the AC side is the same `ac_check` DC-OPF offers — a check, not a
constraint.
