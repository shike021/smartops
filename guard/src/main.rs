use smartops_guard::license::LicenseDecision;
use std::thread;
use std::time::Duration;

fn main() {
    let decision = LicenseDecision::from_status("active");
    println!(
        "smartops-guard ready: collection={}, ai_analysis={}, playbook_execution={}",
        decision.allows("collection"),
        decision.allows("ai_analysis"),
        decision.allows("playbook_execution")
    );

    if std::env::var("SMARTOPS_GUARD_ONESHOT").as_deref() == Ok("1") {
        return;
    }

    loop {
        thread::sleep(Duration::from_secs(3600));
    }
}
