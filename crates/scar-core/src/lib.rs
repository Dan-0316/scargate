#![forbid(unsafe_code)]

use std::fmt::Write;

use sha2::{Digest, Sha256};

pub mod engine;
pub mod matcher;
pub mod operation;
pub mod patch;
pub mod path;
pub mod playbook;
pub mod redact;
pub mod schema;
pub mod scope;
pub mod shell;
pub mod witness;

// Gate and Playbook contain ordered fields and vectors, never unordered maps.
fn snapshot_sha256(snapshot: &impl serde::Serialize) -> String {
    let bytes = serde_json::to_vec(snapshot).expect("policy snapshots are JSON data");
    sha256_hex(&bytes)
}

pub fn sha256_hex(bytes: &[u8]) -> String {
    let mut hex = String::with_capacity(64);
    for byte in Sha256::digest(bytes) {
        write!(hex, "{byte:02x}").unwrap();
    }
    hex
}
