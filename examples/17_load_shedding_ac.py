"""Load shedding at AC physics: what a stressed network serves, and what the rest is worth.

What this shows:

* ``OpfAcOptions(load_shed_cost=VOLL)`` — every load with no bid may be served anywhere in
  ``[0, p_mw]`` at its own power factor, and each MW it is not served costs ``VOLL`` dollars an
  hour (ADR-035). A network that has no AC-feasible point at its full load stops being
  infeasible and gets a priced answer instead.
* Where the shedding lands and what it does to prices: the shed MW sit at the buses the network
  cannot reach, and no bus price rises above ``VOLL``.
* The value of lost load as a design knob: a ``VOLL`` below the dear units' cost sheds load
  rather than run them, a high one runs everything it can first.
* The same thing in the nodal market: ``market.solve_nodal_ac`` settles only the load that was
  served, at the AC LMPs, so the shed MW pay nothing and the report says how many there were.

Runs from any directory, with no repository clone: ``python 17_load_shedding_ac.py``.
"""

from __future__ import annotations

from mambo_power import cases, opf
from mambo_power.market import MarketNodalAcOptions, solve_nodal_ac
from mambo_power.model import Scenario

net = cases.load("derived/case14_rated")
for load in net.loads:  # a demand peak the network cannot carry: 1.6x everywhere
    load.p_mw *= 1.6
    load.q_mvar *= 1.6
demand = sum(load.p_mw for load in net.loads)

# --- 1. Without shedding the stressed case has no AC solution ------------------------------------
plain = opf.solve_ac_opf(net)
print(f"demand {demand:.1f} MW; without shedding: {plain.status}")

# --- 2. With shedding it has a priced one ---------------------------------------------------------
voll = 1000.0
shed = opf.solve_ac_opf(net, opf.OpfAcOptions(load_shed_cost=voll))
assert shed.status == "Optimal"
print(f"\nVOLL {voll:.0f} $/MWh: {shed.iterations} LP steps, {shed.shed_mw:.2f} MW shed")
print(f"  generation {shed.objective_cost:10.2f} $/h")
print(f"  shed cost  {shed.shed_cost:10.2f} $/h  (= VOLL x shed MW; beside the cost, not in it)")
for ld in shed.loads:
    if ld.shed_mw > 1e-3:
        print(f"  {ld.id} at {ld.bus}: served {ld.p_mw:.2f} of {ld.p_mw + ld.shed_mw:.2f} MW")

# --- 3. Prices stay under VOLL; the shed bus sets its own ---------------------------------------
lmp = {b.id: b.lmp_p for b in shed.buses}
print(f"\nAC LMP from {min(lmp.values()):.2f} to {max(lmp.values()):.2f} $/MWh (VOLL {voll:.0f})")
for ld in shed.loads:
    if ld.shed_mw > 1e-3:
        print(f"  {ld.bus} (shedding) {lmp[ld.bus]:.2f} $/MWh")

# --- 4. VOLL is a design knob ------------------------------------------------------------------
print("\nVOLL    shed MW   generation $/h   highest LMP")
for price in (35.0, 100.0, 1000.0, 5000.0):
    run = opf.solve_ac_opf(net, opf.OpfAcOptions(load_shed_cost=price))
    assert run.status == "Optimal"
    print(
        f"{price:6.0f} {run.shed_mw:9.2f} {run.objective_cost:16.2f} "
        f"{max(b.lmp_p for b in run.buses):12.2f}"
    )
print("(a VOLL under the dear units' marginal cost sheds load rather than run them)")

# --- 5. The market settles what was served -----------------------------------------------------
market = solve_nodal_ac(
    Scenario(network=net), MarketNodalAcOptions(opf=opf.OpfAcOptions(load_shed_cost=voll))
)
assert market.status == "Optimal"
print(
    f"\nmarket: load pays {market.total_load_payment:.2f} $/h for {demand - market.shed_mw:.2f} MW"
)
print(f"        generators receive {market.total_generator_receipts:.2f} $/h")
print(f"        surplus {market.merchandising_surplus:.2f} $/h (loss and congestion rent)")
print(f"        {market.shed_mw:.2f} MW unserved, exposure {market.shed_cost:.2f} $/h at VOLL")
