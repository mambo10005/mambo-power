"""Corrective N-2 in the SCOPF (ADR-034): a branch pair may be corrected back under the normal
rating by a redispatch within the ramps, as a single outage is (ADR-021).

The hand case is three identical parallel lines ``b1 → b2`` (``x = 0.1``, 40 MVA normal, 60
emergency), ``g1`` at ``b1`` ($10, unlimited), ``g2`` at ``b2`` ($20, ramp ``Δ``) and 90 MW of
load at ``b2``, so ``90 − x`` MW (``x`` = ``g2``'s base dispatch) crosses the lines. A pair outage
leaves one line carrying all of it: the immediate flow needs ``90 − x <= 60`` (``x >= 30``, the
preventive N-2 of ADR-025) and, corrected, ``90 − x^c <= 40`` with ``x^c <= x + Δ``. A single
outage leaves two lines and never binds. Cost ``900 + 10x``:

* without ``corrective_pairs``: ``x = 30``, 1200, whatever ``Δ``;
* ``Δ = 10``: ``x >= 40``, 1300, the ramp binding;
* ``Δ = 30`` or unlimited: ``x >= 30`` still, 1200 — the corrected state ``x^c = 50`` is
  reachable and the correction costs nothing.

In every corrected state ``g2 = 50``, ``g1 = 40`` and the surviving line sits exactly at 40 MW.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from mambo_power.model import Branch, Bus, Generator, Load, Network, PolynomialCost
from mambo_power.opf import ScopfOptions, solve_scopf


def _gen(gen_id: str, bus: str, cost: float, ramp: float | None) -> Generator:
    return Generator(
        id=gen_id,
        bus=bus,
        p_mw=0.0,
        q_mvar=0.0,
        p_min_mw=0.0,
        p_max_mw=200.0,
        q_min_mvar=0.0,
        q_max_mvar=0.0,
        v_set_pu=1.0,
        ramp_up_mw=ramp,
        ramp_down_mw=ramp,
        cost=PolynomialCost(coefficients=[cost, 0.0]),
    )


def _parallel(g2_ramp: float | None) -> Network:
    return Network(
        base_mva=100.0,
        buses=[Bus(id="b1", base_kv=138.0, type="slack"), Bus(id="b2", base_kv=138.0, type="pv")],
        branches=[
            Branch(
                id=f"l{k}",
                from_bus="b1",
                to_bus="b2",
                r=0.0,
                x=0.1,
                b=0.0,
                rating_mva=40.0,
                rating_emergency_mva=60.0,
            )
            for k in (1, 2, 3)
        ],
        generators=[_gen("g1", "b1", 10.0, None), _gen("g2", "b2", 20.0, g2_ramp)],
        loads=[Load(id="ld2", bus="b2", p_mw=90.0, q_mvar=0.0)],
    )


def _options(*, corrective_pairs: bool) -> ScopfOptions:
    return ScopfOptions(corrective=True, branch_pairs=True, corrective_pairs=corrective_pairs)


@pytest.mark.parametrize(
    ("ramp", "cost", "g2"), [(10.0, 1300.0, 40.0), (30.0, 1200.0, 30.0), (None, 1200.0, 30.0)]
)
def test_the_parallel_lines_match_the_hand_derivation(
    ramp: float | None, cost: float, g2: float
) -> None:
    result = solve_scopf(_parallel(ramp), _options(corrective_pairs=True))

    assert result.status == "Optimal", result.message
    assert result.secure and result.corrected_secure
    assert result.objective_cost == pytest.approx(cost)
    assert {g.id: g.p_mw for g in result.generators} == pytest.approx({"g1": 90 - g2, "g2": g2})
    pairs = {tuple(c.outage_ids): c for c in result.corrections if c.outage_kind == "pair"}
    assert set(pairs) == {("l1", "l2"), ("l1", "l3"), ("l2", "l3")}
    for ids, correction in pairs.items():
        assert correction.outage_kind == "pair" and correction.outage_id == ids[0]
        assert {r.id: r.p_mw for r in correction.redispatch} == pytest.approx(
            {"g1": 40.0, "g2": 50.0}
        )
        assert correction.confirmed_max_loading == pytest.approx(1.0)
        (row,) = correction.constraints
        assert row.outage_ids == list(ids) and row.rating_mva == 40.0
        assert abs(row.post_contingency_flow_mw) == pytest.approx(40.0)


def test_without_corrective_pairs_a_pair_is_secured_preventively_only() -> None:
    result = solve_scopf(_parallel(10.0), _options(corrective_pairs=False))

    assert result.status == "Optimal" and result.objective_cost == pytest.approx(1200.0)
    assert all(c.outage_kind == "branch" for c in result.corrections)


def test_a_pair_that_no_ramp_can_correct_is_infeasible_and_shedding_covers_it() -> None:
    net = _parallel(10.0)
    # capped at 35 MW, g2 cannot reach the 50 MW a corrected pair needs
    capped = net.model_copy(deep=True)
    capped.generators[1].p_max_mw = 35.0
    assert solve_scopf(capped, _options(corrective_pairs=True)).status == "Infeasible"

    shedding = ScopfOptions(
        corrective=True, branch_pairs=True, corrective_pairs=True, load_shed_cost=1000.0
    )
    result = solve_scopf(capped, shedding)
    assert result.status == "Optimal", result.message
    assert result.shed_cost > 0.0 and result.corrected_secure


def test_corrective_pairs_needs_corrective_and_branch_pairs() -> None:
    with pytest.raises(ValidationError, match="corrective_pairs"):
        ScopfOptions(corrective_pairs=True)
    with pytest.raises(ValidationError, match="corrective_pairs"):
        ScopfOptions(corrective=True, corrective_pairs=True)
