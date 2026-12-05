# AC optimal power flow

`opf.solve_ac_opf` finds the cheapest dispatch of the **full AC network**: active and reactive
output of every generator, the voltage at every bus, losses, and apparent-power flow at both ends
of every branch, all inside their limits. It is what the [DC-OPF](opf.md) approximates: the DC
dispatch is routinely AC-infeasible (that is what its `ac_check` reports), and its LMPs carry
no loss or voltage term. The decision record is [ADR-018](../design/decisions.md).

| Entry point | Returns |
| --- | --- |
| `opf.solve_ac_opf(net, options=None)` | `OpfAcResult` |
| `opf.ac_opf(arr, cost_coeffs, options, v_min_pu=…, v_max_pu=…, pwl_costs=None)` | `AcOpfSolution` (positional) |
| `jobs.run(SolveRequest(kind="opf.ac", ...))` | `OpfAcResult` |

Runnable script: [`16_ac_opf.py`](../examples/index.md#16-ac-optimal-power-flow).

## Formulation

MATPOWER's `opf` in polar form, with apparent-power line limits (`opf.flow_lim = 'S'`). The
decision vector is \(x = [V_a, V_m, P_g, Q_g]\): every bus angle (the slack's pinned at 0) and
magnitude, every generator's active and reactive output. Minimise \(\sum_g c_g(P_g)\) — the same
polynomial or convex piecewise-linear costs the DC-OPF takes — subject to

- the AC nodal balance at every bus, \(\operatorname{Re}/\operatorname{Im}\bigl(V \cdot
  \overline{Y V}\bigr) + S_\text{load} - C_g S_g = 0\), the mismatch the
  [power flow](power-flow.md) drives to zero, now with \(P_g, Q_g\) free;
- \(v_\min \le V_m \le v_\max\) at every bus (`Bus.v_min_pu` / `v_max_pu`; a bus without them
  takes `OpfAcOptions.v_default_min_pu` / `v_default_max_pu`, 0.9 / 1.1);
- \([p_\min, p_\max]\) and \([q_\min, q_\max]\) on every generator;
- \(|S_\text{from}|^2 \le r^2\) and \(|S_\text{to}|^2 \le r^2\) on every rated branch; an unrated
  branch has no row;
- \(\theta_\min \le V_a^\text{from} - V_a^\text{to} \le \theta_\max\) on every branch with an
  angle-difference limit (`Branch.angle_min_deg` / `angle_max_deg`, MATPOWER's `ANGMIN` /
  `ANGMAX`; [ADR-029](../design/decisions.md)); a branch without one has no row. The angle
  difference is linear in \(V_a\), so these rows are exact in every LP step, carried with the
  same elastic slacks as the flow limits;
- with `OpfAcOptions(elastic_demand=True)` ([ADR-030](../design/decisions.md)), every load with
  a `bid` is served at \(P_d \in [0, p_\text{mw}]\) at its own power factor
  (\(Q_d = P_d \cdot q_\text{mvar} / p_\text{mw}\)), and its concave bid value leaves the
  objective: minimise \(\sum_g c_g(P_g) - \sum_d \text{value}_d(P_d)\). \(-\text{value}_d\) is
  convex, so it is carried exactly like a quadratic cost — as chords through the current
  \(P_d\) — or, for a piecewise-linear bid, as its own segments. A load without a bid, or any
  load when the option is off (the default, like `solve_dc_opf`), is fixed.

## How it is solved: trust-region sequential LP

The package owns its solvers on numpy, scipy and HiGHS, and HiGHS's simplex is the one solver
here whose every answer and dual is trustworthy to machine precision — so the nonlinear problem
is solved as a sequence of LPs rather than by an interior-point NLP code.

At the current point every constraint is replaced by its first-order expansion: the nodal
balance by the Newton Jacobian \(\partial S_\text{bus} / \partial V\) — the matrix the power flow
factorises — and each apparent-power limit by \(2P\,dP + 2Q\,dQ\) of \(\partial S_\text{br} /
\partial V\). The step is confined to a trust region on \(V_a\), \(V_m\) and \(P_g\). A quadratic
cost is carried as **convex chords** of the true curve through the current dispatch — eight
across the \(P_g\) trust region plus one out to each bound — in the same epigraph encoding the
DC-OPF uses for piecewise-linear costs. Because the current dispatch is itself a breakpoint, the
LP returns a zero \(P_g\) step exactly when the marginal price lies between the two chord slopes
meeting there, a subgradient test whose width shrinks with the radius.

A step is followed by a **restoration**: an AC power flow at the LP's point by the package's own
Newton solver, generator buses holding the LP's magnitude, the slack its angle, every other
voltage floating, the balance closed by the slack unit's \(P_g\) and the generator buses' \(Q_g\)
within their limits (with the power flow's own Q-limit rounds). What a first-order step leaves of
the nodal residual is second order, and this removes it, so the merit function sees the cost and
not the linearisation error. The restored point is accepted when an \(\ell_1\) merit function
(cost plus a penalty on any residual) decreases as the model predicted, and the radii grow or
shrink with the agreement ratio.

Once a feasible point gives a zero step, the radii are cut and the loop continues until the
\(P_g\) radius is below `step_tol_mw`; at that point the step is zero to within a chord of that
width, the point is a KKT point to the same accuracy, and the LP's row duals are the nonlinear
problem's Lagrange multipliers. A feasible point the model cannot improve by more than `cost_tol`
of the cost is converged too.

```mermaid
flowchart LR
    S["start: AC power flow<br/>of the declared dispatch"] --> L["LP: linearised balance and<br/>flow rows, chord costs,<br/>trust region"]
    L --> R["restoration: Newton power<br/>flow at the LP's point"]
    R --> M{"merit decreased<br/>as predicted?"}
    M -->|yes: accept,<br/>grow radii| L
    M -->|no: shrink radii| L
    L -->|zero step, feasible| C["cut radii; below step_tol_mw:<br/>KKT point, duals are the LMPs"]
```

**What this is and is not.** A local method: it converges to a KKT point of a non-convex problem,
the same guarantee MATPOWER's MIPS, PYPOWER's PIPS and every production AC-OPF offers. From the
power-flow start it reaches, on every bundled case, the optimum MATPOWER publishes. It is not an
interior-point method: a first-order model converges linearly, so expect some tens of LPs (34 on
case14, 50 on case300), each a sparse problem HiGHS solves in milliseconds.

## Parity

| case | published `runopf` objective, $/h | `solve_ac_opf` | relative |
| --- | --- | --- | --- |
| case14 | 8081.53 | 8081.52 | 6e-7 |
| case30 | 576.89 | 576.90 | 1.5e-5 |
| case_ieee30 | 8906.14 | 8906.14 | 4e-7 |
| case57 | 41737.79 | 41737.79 | 6e-8 |
| case118 | 129660.69 | 129660.95 | 2e-6 |
| case300 | 719725.11 | 719725.13 | 3e-8 |

MATPOWER's published values (its manual's case table) are reached by a primal-dual interior-point
method; the two share nothing but the problem. case14's published dispatch (194.33 / 36.72 /
28.74 / 0 / 8.49 MW) and bus-1 LMP (36.72 $/MWh) are reproduced as well, and
`tests/parity/test_ac_opf_vs_pandapower.py` checks cost, dispatch and voltages against pandapower's
`runopp` (PYPOWER's PIPS) on five of them. A hand case in `tests/unit/test_opf_ac.py` is
checked against `scipy.optimize` (SLSQP) with the power-flow equations written out independently.

Two formulation differences had to be stated for the pandapower comparison to mean anything,
and both were found by measuring, not assumed. pandapower's OPF holds the `ext_grid` voltage at
its setpoint where MATPOWER and this solver let the slack voltage float in its band (run blind,
pandapower's cost is higher on every case whose slack setpoint is not already at the band's top,
with the worst voltage difference on the slack bus at exactly the setpoint); the parity test pins
the slack voltage in our network so the two solve the same problem. pandapower's default branch
limit is a current magnitude where MATPOWER's default and ours is apparent power; the two differ
only where a rating binds, which on the bundled cases is case30 alone, and PYPOWER's
apparent-power setting does not run on current scipy (its `d2Sbr_dV2` uses a sparse-matrix
attribute scipy has removed). case30 is therefore held to MATPOWER's published optimum in the
table above and left out of the pandapower comparison.

## The result

`OpfAcResult` carries `generators` (`p_mw`, `q_mvar`, the two bound duals), `buses` (`vm_pu`,
`va_deg`, `lmp_p`, `lmp_q`, the voltage-band dual), `branches` (`p`/`q` at both ends,
`s_from_mva`/`s_to_mva`, `loading_percent` on a rated branch, the two limit duals, `angle_deg`
— the angle difference \(V_a^\text{from} - V_a^\text{to}\) — and `angle_dual`), `loads` (every
in-service load's served `p_mw` / `q_mvar`, `elastic` when its bid set it, and the `bound_dual`
of an elastic load pinned at 0 or at its `p_mw`), plus `objective_cost`, `demand_value` (the
bids' worth of the demand served; the solver minimises `objective_cost − demand_value`),
`losses_mw` and `iterations`. `lmp_p` is the AC LMP: the marginal cost of
active demand at the bus with losses and voltage support priced in, so it varies across the
network even with no branch limit binding — the DC-OPF's LMPs cannot.

## Using it

```python
from mambo_power import cases, opf

net = cases.load("case14")
ac = opf.solve_ac_opf(net)
dc = opf.solve_dc_opf(net)
print(ac.status, ac.iterations, "LP steps")
print(f"AC {ac.objective_cost:.2f} $/h, losses {ac.losses_mw:.2f} MW; DC {dc.objective_cost:.2f}")
print("LMP bus-1 / bus-14: AC", round(ac.buses[0].lmp_p, 2), round(ac.buses[13].lmp_p, 2))
print("                    DC", round(dc.buses[0].lmp, 2), round(dc.buses[13].lmp, 2))
print([(g.id, round(g.p_mw, 2), round(g.q_mvar, 2)) for g in ac.generators])
```

```text
Optimal 34 LP steps
AC 8081.52 $/h, losses 9.29 MW; DC 7642.59
LMP bus-1 / bus-14: AC 36.72 41.2
                    DC 39.02 39.02
[('gen-1', 194.34, 0.0), ('gen-2', 36.71, 23.77), ('gen-3', 28.71, 24.03), ('gen-4', 0.0, 11.55), ('gen-5', 8.52, 8.28)]
```

The AC dispatch costs 5.7 % more than the DC one: it has to cover 9.3 MW of losses and hold every
voltage inside its band, which spreads generation off the slack unit. The DC LMP is one number
everywhere (no limit binds); the AC LMP rises from 36.72 $/MWh at the slack to 41.20 $/MWh at the
far end of the network, the loss and voltage cost of delivering a marginal MW there.

### Angle-difference limits

A limit on the angle across a branch (a stability margin, or MATPOWER's `ANGMIN` / `ANGMAX`)
is one more row, and its dual prices it. Unconstrained, case14 carries 7.43° across `branch-2`
(`bus-1` → `bus-5`); capping it at 6° pulls dispatch off the slack unit and towards the load:

```python
net = cases.load("case14")
net.branches[1].angle_max_deg = 6.0
capped = opf.solve_ac_opf(net)
br = capped.branches[1]
print(f"{capped.objective_cost:.2f} $/h; {br.id} at {br.angle_deg:.2f} deg")
print(f"dual {br.angle_dual:.1f} $/rad.h = {br.angle_dual * 3.14159 / 180:.2f} $/deg.h")
```

```text
8141.36 $/h; branch-2 at 6.00 deg
dual -4431.9 $/rad.h = -77.35 $/deg.h
```

`angle_dual` is \(\partial(\text{cost})/\partial\theta_\max\): negative when the upper limit
binds (relaxing it by a degree would save about 77 $/h here), positive when the lower one does,
0 otherwise. The unit test checks it against a finite difference of the optimum in the cap.

### Elastic demand

A load with a `bid` is a decision when `elastic_demand` is on: it is served up to the point
where its marginal value meets the AC LMP at its bus, losses and voltage support included. Three
of case14's loads bidding a flat 38 $/MWh — between the unconstrained LMPs of about 36 at the
slack end and 41 at the far end:

```python
from mambo_power.model import PolynomialBid

net = cases.load("case14")
for load in net.loads[:3]:  # load-2, load-3, load-4
    load.bid = PolynomialBid(coefficients=[38.0, 0.0])  # worth 38 $/MWh, every MW
ac = opf.solve_ac_opf(net, opf.OpfAcOptions(elastic_demand=True))
lmp = {b.id: b.lmp_p for b in ac.buses}
print(f"{ac.objective_cost:.2f} cost, {ac.demand_value:.2f} value, "
      f"{ac.objective_cost - ac.demand_value:.2f} net $/h")
for ld in ac.loads[:3]:
    print(f"{ld.id}: {ld.p_mw:.2f} MW, LMP {lmp[ld.bus]:.2f}, bound dual {ld.bound_dual:.2f}")
```

```text
5727.36 cost, 3977.29 value, 1750.08 net $/h
load-2: 21.70 MW, LMP 36.39, bound dual -1.61
load-3: 45.60 MW, LMP 38.00, bound dual 0.00
load-4: 37.37 MW, LMP 38.01, bound dual 0.00
```

`load-2` sits near the cheap slack unit where power is worth less than its bid, so it takes
its full 21.7 MW and its bound dual is the gap, LMP − bid; the other two are cut back until the
price at their bus is exactly the bid. `tests/parity/test_ac_opf_elastic_vs_pandapower.py`
checks welfare, served demand and LMPs against pandapower's `runopp` with the bids framed as
sign-flipped `sgen`s (the DC nodal market's oracle convention), and the unit tier against the
SLSQP hand case with the demand added to its decision vector.

### Load shedding

`OpfAcOptions(load_shed_cost=VOLL)` ([ADR-035](../design/decisions.md)) lets every load *without*
a bid be served anywhere in \([0, p_\text{mw}]\), at its own power factor, with each MW not
served costing `VOLL` dollars an hour. It is the elastic machinery above with a flat bid of `VOLL`
per MW, so a stressed network that has no AC-feasible point at its full load stops being
infeasible and gets a priced answer instead, and a bus price can never exceed `VOLL` (the
marginal MW is at worst a shed one). Three things differ from a bid:

- **The report.** A shed load has `elastic=False` and a `shed_mw` (nominal `p_mw` less the
  served `p_mw`); `OpfAcResult.shed_mw` is the total and `shed_cost` is `VOLL ×` that total,
  reported *beside* `objective_cost`, not inside it, and `demand_value` still counts only the
  real bids. A bid load keeps its own bid and is never shed.
- **The price at a shed bus** is the P-balance dual, which prices serving a MW *with its
  reactive power*: it equals `VOLL` only where reactive support is free, and is below it where
  the network also pays to serve the Q that comes with the MW.
- **The penalty.** The merit function is an exact penalty only above every multiplier, and a
  price can reach `VOLL`; `solve_ac_opf` raises `penalty` to `2 × VOLL` where it is lower (the
  options in the provenance are the ones you passed).

case14 at 1.6× demand, which the plain AC-OPF cannot solve:

```python
net = cases.load("derived/case14_rated")
for load in net.loads:
    load.p_mw *= 1.6
    load.q_mvar *= 1.6
print(opf.solve_ac_opf(net).status)
ac = opf.solve_ac_opf(net, opf.OpfAcOptions(load_shed_cost=1000.0))
print(ac.status, f"{ac.shed_mw:.2f} MW shed, {ac.shed_cost:.2f} $/h at VOLL")
print([(ld.id, round(ld.shed_mw, 2)) for ld in ac.loads if ld.shed_mw > 1e-3])
```

```text
IterationLimit
Optimal 9.96 MW shed, 9956.81 $/h at VOLL
[('load-13', 9.96)]
```

The shed MW are at `bus-13`, the corner the lines cannot reach. `VOLL` is also a design knob:
below the dear units' marginal cost it is cheaper to shed than to run them (at 35 $/MWh the same
case sheds 242 MW), above it the shedding settles near the 10 MW the network genuinely cannot
deliver and only the prices follow `VOLL`. The worked sweep is
[`17_load_shedding_ac.py`](../examples/index.md#17-load-shedding-at-ac-physics) and the
[tutorial](../tutorials/06-load-shedding-at-ac-physics.ipynb).

## Scope

Single period, polynomial or convex piecewise-linear costs, apparent-power limits at the normal
rating, angle-difference limits, elastic demand, load shedding. Not modelled: reactive costs, a
security-constrained AC formulation, and a reference that re-slacks when the slack unit hits a
bound (the slack's own active bound is enforced; a residual beyond it is reported as a mismatch).
