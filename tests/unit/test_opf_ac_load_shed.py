"""Load shedding in the AC-OPF and the AC nodal market (ADR-035): a load with no bid may be served
anywhere in ``[0, p_mw]`` and every MW it is not served costs ``OpfAcOptions.load_shed_cost``.

The hand case is ``test_opf_ac.py``'s two buses — a $10 unit at ``b1``, a $30 unit capped at
50 MW at ``b2`` and 100 MW of load at ``b2`` — with the line rated 40 MVA. At most 40 MVA can be
imported, so the load cannot be served: the AC-OPF without shedding has no feasible point. With it:

* ``VOLL = 1000``: the dear unit is worth running for every MW it saves from shedding, so the
  line sits at its rating, the dear unit at its 50 MW cap, and the rest is shed — a little over
  10 MW, since the line also carries reactive power and its losses. The price at ``b2`` is
  ``VOLL`` itself, the marginal MW being a shed one;
* ``VOLL = 20``: below the dear unit's cost, so it is not run and the load is served from the
  import alone; the price at ``b2`` is ``20``.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from mambo_power import cases
from mambo_power.jobs import SolveRequest, run
from mambo_power.market import MarketNodalAcOptions, solve_nodal_ac
from mambo_power.model import Network, PolynomialBid, Scenario
from mambo_power.opf import OpfAcOptions, solve_ac_opf
from mambo_power.results import MarketNodalAcResult
from tests.unit.test_opf_ac import LOAD_P, _two_bus


def _congested() -> Network:
    net = _two_bus()
    net.branches[0].rating_mva = 40.0
    return net


def _shed(voll: float) -> OpfAcOptions:
    return OpfAcOptions(load_shed_cost=voll)


def test_the_congested_pair_is_infeasible_without_shedding() -> None:
    assert solve_ac_opf(_congested()).status != "Optimal"


def test_shedding_at_a_high_voll_runs_the_dear_unit_and_prices_b2_at_voll() -> None:
    result = solve_ac_opf(_congested(), _shed(1000.0))

    assert result.status == "Optimal", result.message
    (load,) = result.loads
    gens = {g.id: g.p_mw for g in result.generators}
    assert gens["dear"] == pytest.approx(50.0, abs=1e-3)
    assert 10.0 < load.shed_mw < 20.0
    assert load.p_mw + load.shed_mw == pytest.approx(LOAD_P)
    assert not load.elastic
    assert result.shed_mw == pytest.approx(load.shed_mw)
    assert result.shed_cost == pytest.approx(1000.0 * load.shed_mw)
    assert result.demand_value == pytest.approx(0.0, abs=1e-6)  # shedding is not a bid
    assert {b.id: b.lmp_p for b in result.buses}["b2"] == pytest.approx(1000.0, rel=1e-4)
    assert max(b.loading_percent or 0.0 for b in result.branches) == pytest.approx(100.0, abs=0.1)
    # the shed share of the load is shed at its own power factor
    assert load.q_mvar == pytest.approx(load.p_mw * 20.0 / LOAD_P)


def test_a_voll_below_the_dear_unit_leaves_it_off() -> None:
    low = solve_ac_opf(_congested(), _shed(20.0))
    high = solve_ac_opf(_congested(), _shed(1000.0))

    assert low.status == "Optimal", low.message
    assert {g.id: g.p_mw for g in low.generators}["dear"] == pytest.approx(0.0, abs=1e-3)
    assert low.shed_mw > high.shed_mw + 30.0
    assert {b.id: b.lmp_p for b in low.buses}["b2"] == pytest.approx(20.0, rel=1e-4)


def test_nothing_is_shed_where_the_load_can_be_served() -> None:
    plain = solve_ac_opf(_two_bus())
    shedding = solve_ac_opf(_two_bus(), _shed(1000.0))

    assert shedding.status == "Optimal", shedding.message
    assert shedding.shed_mw == pytest.approx(0.0, abs=1e-6) and shedding.shed_cost < 1e-3
    assert shedding.objective_cost == pytest.approx(plain.objective_cost, rel=1e-4)
    assert [g.p_mw for g in shedding.generators] == pytest.approx(
        [g.p_mw for g in plain.generators], abs=1e-3
    )


def test_a_bid_load_keeps_its_bid_and_is_never_shed() -> None:
    net = cases.load("case14")
    for load in net.loads[:3]:
        load.bid = PolynomialBid(coefficients=[38.0, 0.0])
    result = solve_ac_opf(net, OpfAcOptions(elastic_demand=True, load_shed_cost=5000.0))

    assert result.status == "Optimal", result.message
    assert all(ld.shed_mw == 0.0 for ld in result.loads if ld.elastic)
    assert result.demand_value > 0.0  # only the three real bids


def test_the_nodal_market_settles_the_served_load_at_the_shedding_price() -> None:
    market = solve_nodal_ac(Scenario(network=_congested()), MarketNodalAcOptions(opf=_shed(1000.0)))

    assert market.status == "Optimal", market.message
    assert market.shed_mw > 10.0 and market.shed_cost == pytest.approx(1000.0 * market.shed_mw)
    lmp = {b.id: b.lmp for b in market.buses}
    assert lmp["b2"] == pytest.approx(1000.0, rel=1e-4)
    (load,) = market.loads
    assert market.total_load_payment == pytest.approx(lmp["b2"] * load.p_mw)  # shed MW pay nothing
    assert market.merchandising_surplus > 0.0  # a congestion rent between $10 and $1000


def test_the_job_carries_the_option() -> None:
    reply = run(
        SolveRequest(
            kind="market.nodal_ac",
            network=_congested(),
            options={"opf": {"load_shed_cost": 1000.0}},
        )
    )
    assert reply.status == "ok", reply.error
    assert isinstance(reply.result, MarketNodalAcResult)
    assert reply.result.shed_mw > 10.0


def test_the_price_must_be_positive() -> None:
    with pytest.raises(ValidationError):
        OpfAcOptions(load_shed_cost=0.0)
