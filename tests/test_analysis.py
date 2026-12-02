from analysis import fans, not_following_back


def user(pk, username, full_name=""):
    return {"pk": str(pk), "username": username, "full_name": full_name, "is_private": False}


ALICE = user(1, "alice")
BOB = user(2, "Bob")
CAROL = user(3, "carol")
DAVE = user(4, "dave")


def test_not_following_back_returns_accounts_missing_from_followers():
    following = [ALICE, BOB, CAROL]
    followers = [ALICE, DAVE]
    assert [u["username"] for u in not_following_back(following, followers)] == ["Bob", "carol"]


def test_fans_returns_followers_i_dont_follow():
    following = [ALICE, BOB]
    followers = [ALICE, CAROL, DAVE]
    assert [u["username"] for u in fans(following, followers)] == ["carol", "dave"]


def test_results_are_sorted_case_insensitively():
    following = [user(5, "zed"), user(6, "Amy"), user(7, "bea")]
    assert [u["username"] for u in not_following_back(following, [])] == ["Amy", "bea", "zed"]


def test_compares_by_pk_not_username():
    renamed = user(1, "alice_new")  # same account, new username
    assert not_following_back([ALICE], [renamed]) == []


def test_pk_type_does_not_matter():
    assert not_following_back([{"pk": 1, "username": "a"}], [{"pk": "1", "username": "a"}]) == []


def test_duplicates_are_removed():
    assert not_following_back([ALICE, ALICE, BOB], []) == [ALICE, BOB]


def test_empty_inputs():
    assert not_following_back([], []) == []
    assert fans([], []) == []


def test_mutuals_appear_in_neither_list():
    assert not_following_back([ALICE], [ALICE]) == []
    assert fans([ALICE], [ALICE]) == []
