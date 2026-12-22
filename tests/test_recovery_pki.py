from synapse.pki.spec import IDENTITIES


def test_recovery_identities_are_issued_by_the_existing_ca():
    assert list(IDENTITIES)[-3:-1] == ["recovery", "recovery-agent"]
    gate, agent = IDENTITIES["recovery"], IDENTITIES["recovery-agent"]
    assert gate.ip == ("127.0.0.1",) and gate.server and not gate.client
    assert agent.client and not agent.server and not agent.ip and not agent.dns
