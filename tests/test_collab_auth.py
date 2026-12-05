"""Shared boards: proving you may join (HMAC, share codes) and who you are (Negotiate), strict mode."""

from __future__ import annotations

from test_collab_session import board, close_all, headless, join, pump, share


def test_proofs_need_the_same_secret_password_nonces_and_role():
    from pixelref.builtins.collab import auth

    key = auth.join_key("token", "pw")
    sn, cn = auth.nonce(), auth.nonce()
    good = auth.proof(key, sn, cn, "member")
    assert auth.check(key, sn, cn, "member", good)
    assert not auth.check(auth.join_key("token", "other"), sn, cn, "member", good)
    assert not auth.check(key, sn, cn, "manager", good)  # a reflected proof doesn't pass
    assert not auth.check(key, auth.nonce(), cn, "member", good)


def test_share_codes_round_trip_and_reject_typos():
    from pixelref.builtins.collab import sharecode

    code = sharecode.ShareCode("192.168.1.42", 47821, sharecode.new_secret(), "a1b2c3d4")
    text = code.text()
    assert text.startswith("PXR-")
    back = sharecode.parse(text.lower().replace("-", " "))
    assert back == code
    broken = text[:-1] + ("A" if text[-1] != "A" else "B")
    try:
        sharecode.parse(broken)
    except ValueError:
        pass
    else:
        raise AssertionError("a mistyped code was accepted")


class FakeContext:
    """A Negotiate exchange in two round trips; the server names ``principal`` at the end."""

    def __init__(self, role, principal="STUDIO\\tom", fail=False):
        self.role, self.principal, self.fail = role, principal, fail
        self.complete = False
        self.client_principal = ""
        self.steps = 0

    def step(self, token):
        self.steps += 1
        if self.fail:
            raise OSError("no ticket")
        if self.role == "client":
            return b"first" if token is None else b"second"
        if token == b"first":
            return b"challenge"
        if token == b"second":
            self.complete = True
            self.client_principal = self.principal
            return None
        raise OSError("bad token")


def factories(principal="STUDIO\\tom", fail=False):
    return (lambda **_: FakeContext("client", fail=fail),
            lambda **_: FakeContext("server", principal=principal))


def test_negotiate_verifies_the_account_named_by_the_domain():
    a, b = headless(), headless()
    try:
        manager = board(a, "mai")
        manager.negotiate_factories = factories("STUDIO\\tom")
        a.run("collab.share", port=0)
        member = board(b, "tom")
        member.negotiate_factories = factories()
        _, result = join(manager, b, "tom")
        assert result["ok"], result
        tom = next(p for p in manager.peers.values() if p["display"] == "Tom")
        assert tom["identity"]["verified"] and tom["identity"]["user"] == "tom"
        assert pump(lambda: any(p["identity"].get("verified") for p in member.peers.values()))
    finally:
        close_all(b, a)


def test_the_domains_name_wins_over_the_reported_one():
    a, b = headless(), headless()
    try:
        manager = board(a, "mai")
        manager.negotiate_factories = factories("STUDIO\\realtom")
        a.run("collab.share", port=0)
        board(b, "tom").negotiate_factories = factories()
        join(manager, b, "tom")
        accounts = {p["identity"]["user"] for p in manager.peers.values()}
        assert "realtom" in accounts and "tom" not in accounts
    finally:
        close_all(b, a)


def test_strict_mode_refuses_unverified_accounts_and_honours_the_list():
    a, b, c = headless(), headless(), headless()
    try:
        a.services.get("collab").ctx.settings.setValue("strict", True)
        a.services.get("collab").ctx.settings.setValue("allow", "STUDIO\\tom")
        manager = board(a, "mai")
        manager.negotiate_factories = factories("STUDIO\\tom")
        share(a)
        board(b, "tom").negotiate_factories = factories(fail=True)  # no ticket: unverified
        _, result = join(manager, b, "tom")
        assert not result["ok"] and "verified" in result["why"], result
        board(b, "tom").negotiate_factories = factories()
        _, result = join(manager, b, "tom")
        assert result["ok"], result
        manager.negotiate_factories = factories("STUDIO\\ann")
        board(c, "ann").negotiate_factories = factories()
        _, result = join(manager, c, "ann")
        assert not result["ok"] and "list" in result["why"], result

        # Only the manager restores or deletes snapshots.
        a.run("snapshots.take", "Point")
        assert pump(lambda: b.run("snapshots.list"))
        for command in ("snapshots.restore", "snapshots.delete"):
            try:
                b.run(command, "Point")
            except Exception as exc:  # noqa: BLE001
                assert "manager" in str(exc)
            else:
                raise AssertionError(f"{command} worked for a member in strict mode")
    finally:
        close_all(c, b, a)


def test_loopback_is_only_tried_when_the_manager_runs_on_this_computer():
    s = headless()
    try:
        live = board(s, "tom")
        live.identity = live.identity.__class__(user="tom", machine="toms-pc")
        addresses = ["192.168.13.206", "127.0.0.1"]
        elsewhere = {"manager": {"user": "dan", "machine": "dans-pc"}}
        here = {"manager": {"user": "tom", "machine": "TOMS-PC"}}
        assert live._reachable(addresses, elsewhere) == ["192.168.13.206"]  # noqa: SLF001
        assert live._reachable(addresses, here) == addresses  # noqa: SLF001
        assert live._reachable(["127.0.0.1"], elsewhere) == ["127.0.0.1"]  # noqa: SLF001  (nothing else)
    finally:
        close_all(s)
