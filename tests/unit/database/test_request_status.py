import pytest

from app.database.enums import RequestStatus
from app.database.request_status import is_eligible_nominator, status_change_denial

PENDING = RequestStatus.PENDING
CANCELLED = RequestStatus.CANCELLED
NOMINATED = RequestStatus.NOMINATED


def _denial(
    current: RequestStatus,
    target: RequestStatus,
    *,
    staff: bool = False,
    requester: bool = False,
    cancelled_by_requester: bool = False,
    can_nominate: bool = False,
) -> str | None:
    return status_change_denial(
        current,
        target,
        is_queue_staff=staff,
        is_requester=requester,
        cancelled_by_requester=cancelled_by_requester,
        can_nominate=can_nominate,
    )


class TestStatusChangeDenial:
    @pytest.mark.parametrize("current", list(RequestStatus))
    @pytest.mark.parametrize(
        "target", [s for s in RequestStatus if s not in (CANCELLED, NOMINATED)]
    )
    def test_staff_may_set_ordinary_statuses_from_any_status(
        self, current: RequestStatus, target: RequestStatus
    ) -> None:
        assert _denial(current, target, staff=True) is None

    def test_nomination_needs_an_eligible_staff_member(self) -> None:
        assert _denial(PENDING, NOMINATED, staff=True) is not None
        assert _denial(PENDING, NOMINATED, staff=True, can_nominate=True) is None
        assert _denial(PENDING, NOMINATED, requester=True, can_nominate=True) is not None

    @pytest.mark.parametrize("current", list(RequestStatus))
    def test_cancelling_belongs_to_the_requester_only_while_pending(
        self, current: RequestStatus
    ) -> None:
        assert (_denial(current, CANCELLED, requester=True) is None) == (current == PENDING)
        assert (_denial(current, CANCELLED, staff=True) is None) == (current != PENDING)

    @pytest.mark.parametrize("current", list(RequestStatus))
    def test_staff_who_made_the_request_may_always_cancel(self, current: RequestStatus) -> None:
        assert _denial(current, CANCELLED, staff=True, requester=True) is None

    def test_requester_may_reopen_only_their_own_cancellation(self) -> None:
        assert _denial(CANCELLED, PENDING, requester=True, cancelled_by_requester=True) is None
        assert _denial(CANCELLED, PENDING, requester=True) is not None
        assert _denial(CANCELLED, PENDING, cancelled_by_requester=True) is not None

    @pytest.mark.parametrize("target", [s for s in RequestStatus if s not in (CANCELLED, PENDING)])
    def test_requester_may_not_set_other_statuses(self, target: RequestStatus) -> None:
        assert _denial(CANCELLED, target, requester=True, cancelled_by_requester=True) is not None

    def test_a_stranger_may_not_change_anything(self) -> None:
        assert _denial(PENDING, CANCELLED) is not None
        assert _denial(PENDING, RequestStatus.ACCEPTED) is not None


class TestIsEligibleNominator:
    @pytest.mark.parametrize("identifier", ["nat", "bng", "bng_limited"])
    def test_nominating_group_with_a_matching_mode(self, identifier: str) -> None:
        groups = [{"identifier": identifier, "playmodes": ["taiko"]}]

        assert is_eligible_nominator(groups, {"osu", "taiko"})

    @pytest.mark.parametrize(
        "groups",
        [
            None,
            [],
            [{"identifier": "gmt", "playmodes": ["osu"]}],
            [{"identifier": "bng", "playmodes": ["mania"]}],
            [{"identifier": "bng", "playmodes": None}],
        ],
    )
    def test_not_eligible(self, groups: list[dict[str, object]] | None) -> None:
        assert not is_eligible_nominator(groups, {"osu"})
