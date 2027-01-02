"""Release/operations baseline stays loopback-only, gated and TLS-fronted."""

import verify_release_baseline


def test_release_baseline():
    checks = verify_release_baseline.verify()
    assert checks["loopback_only"] and checks["read_only"]
    assert checks["cap_drop"] and checks["no_new_privileges"]
    assert checks["tls_proxy"] and checks["admission_gate"]
    assert checks["rollback_drill"] and checks["endurance_24h_72h"]
