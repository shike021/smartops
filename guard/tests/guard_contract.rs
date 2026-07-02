use smartops_guard::license::LicenseDecision;
use smartops_guard::signature::{sign_payload, verify_signature};

#[test]
fn active_license_allows_commercial_v1_capabilities() {
    let decision = LicenseDecision::from_status("active");

    assert!(decision.allows("collection"));
    assert!(decision.allows("ai_analysis"));
    assert!(decision.allows("playbook_execution"));
    assert!(decision.allows("asset_write"));
}

#[test]
fn grace_license_allows_collection_and_reports_only() {
    let decision = LicenseDecision::from_status("grace");

    assert!(decision.allows("collection"));
    assert!(decision.allows("weekly_report"));
    assert!(!decision.allows("asset_write"));
    assert!(!decision.allows("ai_analysis"));
    assert!(!decision.allows("playbook_execution"));
}

#[test]
fn package_signature_verification_rejects_tampering() {
    let payload = r#"{"package":"playbooks","version":"0.1.0"}"#;
    let secret = "release-signing-secret";
    let signature = sign_payload(payload, secret);

    assert!(verify_signature(payload, &signature, secret));
    assert!(!verify_signature(
        r#"{"package":"playbooks","version":"0.1.1"}"#,
        &signature,
        secret
    ));
}
