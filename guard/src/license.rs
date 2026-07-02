#[derive(Debug, Clone, PartialEq, Eq)]
pub struct LicenseDecision {
    status: String,
}

impl LicenseDecision {
    pub fn from_status(status: &str) -> Self {
        Self {
            status: status.to_string(),
        }
    }

    pub fn allows(&self, capability: &str) -> bool {
        match self.status.as_str() {
            "active" => matches!(
                capability,
                "read"
                    | "collection"
                    | "weekly_report"
                    | "asset_write"
                    | "ai_analysis"
                    | "playbook_execution"
            ),
            "grace" => matches!(capability, "read" | "collection" | "weekly_report"),
            "read_only" | "unlicensed" => capability == "read",
            _ => false,
        }
    }
}
