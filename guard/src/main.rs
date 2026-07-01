use smartops_guard::license::LicenseDecision;

fn main() {
    let decision = LicenseDecision::from_status("active");
    println!(
        "smartops-guard ready: collection={}, ai_analysis={}, playbook_execution={}",
        decision.allows("collection"),
        decision.allows("ai_analysis"),
        decision.allows("playbook_execution")
    );
}

