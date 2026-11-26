"""Rate-limit recovery and operator stop retries; no robot or listening socket."""
import asyncio
from types import SimpleNamespace

import httpx
import pytest

from fleet.server.map_pose_service import MapPoseService
from fleet.swarm.transport import RobotApiError
from fleet.swarm.transport_helpers import check_response
from fleet.traffic.trip_lease import TripLease
from test_trip_runner import _plan, _setup, run


@pytest.mark.parametrize("header, detail, expected", [
    ("3", None, 3.0), ("invalid", {"retry_after_s": 2}, 2.0),
    ("Fri, 27 Nov 2026 00:00:03 GMT", None, 3.0),
    ("NaN", None, None), ("-1", None, None),
])
def test_retry_after_survives_robot_error(header, detail, expected):
    response = httpx.Response(429, headers={"Retry-After": header, "Date": "Fri, 27 Nov 2026 00:00:00 GMT"},
                              json={"error": {"code": "RATE_LIMITED", "detail": detail}})
    with pytest.raises(RobotApiError) as caught:
        check_response("r", response)
    assert caught.value.retry_after_s == expected


def test_lease_rate_limit_retries_before_expiry_without_extending_confirmation():
    async def scenario():
        now = 0.0
        requests, lost = [], []

        async def put(robot, body):
            requests.append((now, body["lease_id"]))
            if len(requests) == 1:
                raise RobotApiError(robot, 429, "RATE_LIMITED", "busy", {"retry_after_s": 1})
            return {"renewed": True}

        async def on_lost(live, detail):
            lost.append(detail)

        lease = TripLease(SimpleNamespace(trip_lease=put), lambda: now, 1, on_lost, required=True)
        live = SimpleNamespace(open=True, view={"robot_id": "r", "trip_id": "t", "started_by": "op",
                              "lease": {"state": "held", "lease_id": "l", "renewed_at": 0.0}})

        async def tick(at):
            nonlocal now
            now = at
            lease.period([live])
            await asyncio.gather(*lease._inflight.values())

        await tick(3.0)
        assert live.view["lease"]["state"] == "held" and live.view["lease"]["renewed_at"] == 0
        await tick(3.5)
        assert requests == [(3.0, "l")]
        await tick(4.0)
        assert requests == [(3.0, "l"), (4.0, "l")]
        assert live.view["lease"]["renewed_at"] == 4 and not lost

    asyncio.run(scenario())


def test_long_retry_after_loses_lease_at_actual_deadline_without_reopening():
    async def scenario():
        now, calls, lost = 3.0, [], []

        async def put(robot, body):
            calls.append(now)
            raise RobotApiError(robot, 429, "RATE_LIMITED", "busy", {"retry_after_s": 60})

        async def on_lost(live, detail):
            lost.append(detail)

        lease = TripLease(SimpleNamespace(trip_lease=put), lambda: now, 1, on_lost, required=True)
        live = SimpleNamespace(open=True, view={"robot_id": "r", "trip_id": "t", "started_by": "op",
                              "lease": {"state": "held", "lease_id": "l", "renewed_at": 0.0}})
        for now in (3.0, 7.5, 8.0, 9.0):
            lease.period([live])
            await asyncio.gather(*lease._inflight.values())
        assert calls == [3.0]
        assert live.view["lease"]["state"] == "lost"
        assert lost == [{"lease_reason": "renew_timeout"}]

    asyncio.run(scenario())


def test_state_readers_share_rate_limit_cooldown_and_then_a_fresh_read():
    async def scenario():
        now, calls = 0.0, []

        async def gather(robot):
            calls.append(now)
            if now == 0:
                raise RobotApiError(robot, 429, "RATE_LIMITED", "busy", {"retry_after_s": 1})
            return {"robot_id": robot, "odom_pose": {"x": 0, "y": 0, "yaw": 0, "stamp": 100 + now}}

        service = MapPoseService(lambda: ["r"], gather_rest=gather, clock=lambda: now)
        first = await asyncio.gather(service.state("r"), service.refresh("r", force_rest=True),
                                     return_exceptions=True)
        assert all(isinstance(value, RobotApiError) for value in first) and calls == [0]
        now = 0.5
        with pytest.raises(RobotApiError):
            await service.state("r", after=service.read_number("r"))
        assert calls == [0]
        now = 1.0
        state = await service.state("r", after=service.read_number("r"))
        await service.refresh("r", force_rest=True)
        assert state["odom_pose"]["stamp"] == 101 and calls == [0, 1]

    asyncio.run(scenario())


@pytest.mark.parametrize("retained", [True, False])
def test_repeated_cancel_retries_unconfirmed_halt_instead_of_returning_old_receipt(retained):
    runner, store, ports = _setup()
    _plan(store, ports, "ring_s:fwd", 0.1, "NW")
    run(runner.start("p1", "op"))
    hold = ports.hold

    async def refused(robot):
        raise RobotApiError(robot, 429, "RATE_LIMITED", "busy")

    ports.hold = refused
    assert run(runner.cancel("p1", "op"))["detail"]["stop_sent"] is False
    ports.hold = hold
    if not retained:
        runner._live.clear()  # the same existing endpoint can retry a journal-only canceled row
    view = run(runner.cancel("p1", "op"))
    assert view["state"] == "canceled" and view["detail"]["stop_sent"] is True
    assert "error" not in view["detail"]


def test_robot_cancel_retries_a_closed_trips_stop():
    runner, store, ports = _setup()
    _plan(store, ports, "ring_s:fwd", 0.1, "NW")
    run(runner.start("p1", "op"))
    hold = ports.hold

    async def refused(robot):
        raise OSError("unreachable")

    ports.hold = refused
    run(runner._stop(runner._live["rosy_60"], "failed", "RATE_LIMITED"))
    ports.hold = hold
    run(runner.cancel_robot("rosy_60", "operator_cancel"))
    assert runner.view("p1")["detail"]["stop_sent"] is True
    assert "error" not in runner.view("p1")["detail"]


def test_robot_cancel_retries_an_unconfirmed_alignment_stop():
    runner, _, ports = _setup()
    runner._unconfirmed_align_stops.add("rosy_60")

    async def stopped(robot):
        return {"state": "stopped"}

    ports.rotate_stop = stopped
    run(runner.cancel_robot("rosy_60", "operator_cancel"))
    assert runner.aligning_robots() == []


def test_precision_pose_rate_limit_waits_without_ending_a_held_trip():
    runner, store, ports = _setup()
    _plan(store, ports, "ring_s:fwd", 0.1, "NW")
    run(runner.start("p1", "op"))
    live = runner._live["rosy_60"]
    live.view["detail"]["nav2_binding_id"] = "binding"
    live.view["lease"] = {"state": "held", "renewed_at": runner.lease.now()}

    async def limited(robot):
        raise RobotApiError(robot, 429, "RATE_LIMITED", "busy")

    runner.named_stop_pose_state = limited
    run(runner._step(live))
    assert live.open and live.view["state"] == "link_wait"
    assert live.view["wait"]["kind"] == "state_unread"


def test_pose_polling_shares_state_but_halt_evidence_reads_core_again(tmp_path):
    from test_map_pose_service import _app

    app, robot = _app(tmp_path)
    runner, service = app.state.trip_runner, app.state.map_pose

    async def scenario():
        robot.calls.clear()
        await asyncio.gather(service.state("r1"), runner.named_stop_pose_state("r1"))
        assert robot.calls.count(("state",)) == 1
        runner._fence("r1")
        await runner.named_stop_pose_state("r1")
        assert robot.calls.count(("state",)) == 2
        await runner.halts.read_stop_state("r1")
        assert robot.calls.count(("state",)) == 3

    asyncio.run(scenario())


def test_state_cooldown_does_not_hide_a_replacement_client():
    async def scenario():
        class Client:
            async def state(self):
                raise RobotApiError("r", 429, "RATE_LIMITED", "busy", {"retry_after_s": 60})

        clients = {"r": Client()}
        service = MapPoseService(lambda: ["r"], client_identity=clients.get, clock=lambda: 0)
        with pytest.raises(RobotApiError):
            await service.state("r")

        class Replacement:
            async def state(self):
                return {"robot_id": "r", "mode": "IDLE"}

        clients["r"] = Replacement()
        assert await service.state("r") == {"robot_id": "r", "mode": "IDLE"}

    asyncio.run(scenario())


def test_precision_start_admission_still_reads_directly_after_alignment():
    from fleet.server.named_stop_map_pose import read_precision_pose

    runner, store, _ = _setup()
    reads = []

    async def direct(robot):
        reads.append(robot)
        return {}

    async def cached(robot):
        raise AssertionError("start admission must not reuse pre-alignment state")

    runner.named_stop_state, runner.named_stop_pose_state = direct, cached
    assert run(read_precision_pose(runner, "rosy_60", store.active()[0])) is None
    assert reads == ["rosy_60"]


def test_state_rate_limit_uses_exponential_backoff_without_retry_after():
    async def scenario():
        now, calls = 0.0, []

        async def limited(robot):
            calls.append(now)
            raise RobotApiError(robot, 429, "RATE_LIMITED", "busy")

        service = MapPoseService(lambda: ["r"], gather_rest=limited, clock=lambda: now)
        for now in (0.0, 0.2, 0.25, 0.5, 0.75, 1.0, 1.75):
            with pytest.raises(RobotApiError):
                await service.state("r")
        assert calls == [0.0, 0.25, 0.75, 1.75]

    asyncio.run(scenario())


@pytest.mark.parametrize("status, code", [(404, "NOT_FOUND"), (409, "TRIP_LEASED"), (403, "FORBIDDEN")])
def test_actual_lease_refusals_still_stop_immediately(status, code):
    async def scenario():
        lost = []

        async def put(robot, body):
            raise RobotApiError(robot, status, code, "refused")

        async def on_lost(live, detail):
            lost.append(detail)

        lease = TripLease(SimpleNamespace(trip_lease=put), lambda: 3.0, 1, on_lost, required=True)
        live = SimpleNamespace(open=True, view={"robot_id": "r", "trip_id": "t", "started_by": "op",
                              "lease": {"state": "held", "lease_id": "l", "renewed_at": 0.0}})
        lease.period([live])
        await asyncio.gather(*lease._inflight.values())
        assert live.view["lease"]["state"] == "lost" and len(lost) == 1

    asyncio.run(scenario())
