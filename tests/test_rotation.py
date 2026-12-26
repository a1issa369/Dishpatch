from dishpatch.rotation import next_in_rotation


def test_empty_roster():
    assert next_in_rotation([], None) is None


def test_starts_at_front():
    assert next_in_rotation([3, 1, 2], None) == 1


def test_cycles_and_wraps():
    assert next_in_rotation([1, 2, 3], 1) == 2
    assert next_in_rotation([1, 2, 3], 3) == 1


def test_previous_assignee_left():
    # 2 left the house; the turn goes to the next id after 2, not back to the start
    assert next_in_rotation([1, 3, 4], 2) == 3
    assert next_in_rotation([1, 3], 5) == 1


def test_single_roommate():
    assert next_in_rotation([7], 7) == 7
