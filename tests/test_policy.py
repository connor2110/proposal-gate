import pytest

from proposal_gate import Action, BodyRefused, Endpoint, NotAllowed, Policy, Request

from .conftest import POLICY


def test_builds_a_checked_request():
    req = POLICY.request("set_value", {"value": 5}, key="abc")
    assert req == Request("set_value", "PUT", "/keys/abc", {"value": 5})


@pytest.mark.parametrize("bad", ["../x", "a/b", "A", "", "abc?x=1", "a%2f", "abcdefghijk"])
def test_path_parameters_must_match_their_pattern(bad):
    with pytest.raises(ValueError):
        POLICY.request("set_value", {"value": 1}, key=bad)


def test_unknown_action_is_not_allowed():
    with pytest.raises(NotAllowed):
        POLICY.request("drop_everything")


def test_stored_request_is_rechecked_whole():
    ok = Request("set_value", "PUT", "/keys/abc", {"value": 1})
    POLICY.check_request(ok)
    for bad in [
        Request("set_value", "POST", "/keys/abc", {"value": 1}),  # wrong method
        Request("set_value", "PUT", "/admin/reset", {"value": 1}),  # path of another route
        Request("set_value", "PUT", "/keys/abc/../x", {"value": 1}),
        Request("delete_key", "DELETE", "/keys/ABC", {}),
    ]:
        with pytest.raises(NotAllowed):
            POLICY.check_request(bad)


def test_body_keys_and_checks():
    with pytest.raises(BodyRefused):
        POLICY.request("set_value", {}, key="a")  # missing
    with pytest.raises(BodyRefused):
        POLICY.request("set_value", {"value": 1, "extra": 2}, key="a")  # unknown key
    with pytest.raises(BodyRefused):
        POLICY.request("set_value", {"value": -1}, key="a")  # the check
    with pytest.raises(BodyRefused):
        POLICY.request("set_value", {"value": True}, key="a")
    with pytest.raises(BodyRefused):
        POLICY.request("delete_key", {"anything": 1}, key="a")
    assert POLICY.request("set_value", {"value": 1, "note": "x"}, key="a").body["note"] == "x"


def test_reads_are_get_only_and_listed():
    assert POLICY.check_read("GET", "/keys/abc", ["verbose"]).template == "/keys/{key}"
    with pytest.raises(NotAllowed):
        POLICY.check_read("POST", "/keys/abc")
    with pytest.raises(NotAllowed):
        POLICY.check_read("GET", "/keys/abc", ["drop"])
    with pytest.raises(NotAllowed):
        POLICY.check_read("GET", "/admin")
    with pytest.raises(NotAllowed):
        POLICY.check_read("GET", "/keys/abc/extra")


def test_policy_mistakes_fail_at_build_time():
    with pytest.raises(KeyError):
        Policy(params={}, actions=[Action("x", "PUT", "/a/{id}")])
    with pytest.raises(ValueError):
        Policy(params={"id": r".+"}, actions=[])  # accepts "/" and ".."
    with pytest.raises(ValueError):
        Policy(params={}, actions=[Action("x", "PUT", "/a"), Action("x", "PUT", "/b")])
    with pytest.raises(ValueError):
        Endpoint("/a", method="POST")
    with pytest.raises(ValueError):
        Action("Bad Name", "PUT", "/a")
