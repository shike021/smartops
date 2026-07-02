pub fn sign_payload(payload: &str, secret: &str) -> String {
    let mut hash: u64 = 0xcbf29ce484222325;
    for byte in secret.as_bytes().iter().chain(payload.as_bytes()) {
        hash ^= u64::from(*byte);
        hash = hash.wrapping_mul(0x100000001b3);
    }
    format!("sig-v1-{hash:016x}")
}

pub fn verify_signature(payload: &str, signature: &str, secret: &str) -> bool {
    constant_time_eq(
        signature.as_bytes(),
        sign_payload(payload, secret).as_bytes(),
    )
}

fn constant_time_eq(left: &[u8], right: &[u8]) -> bool {
    if left.len() != right.len() {
        return false;
    }
    let mut diff = 0u8;
    for (a, b) in left.iter().zip(right.iter()) {
        diff |= a ^ b;
    }
    diff == 0
}
