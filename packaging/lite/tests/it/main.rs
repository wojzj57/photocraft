//! Integration tests for the portable kit's contracts: canonical ZIP, strict re-read,
//! verification summary assertion and kit resource integrity. One binary per crate.

#![allow(dead_code)]

use std::collections::BTreeMap;
use std::fs;

use serde_json::{Value, json};

// The same canonical writer/reader logic, exercised by including the tool's modules here
// (no second implementation). `#![allow(dead_code)]` only covers this test crate's inclusion:
// the binary itself is clippy-clean under -D warnings.
#[path = "../../src/kit.rs"]
mod kit;
#[path = "../../src/package.rs"]
mod package;
#[path = "../../src/source.rs"]
mod source;
#[path = "../../src/support.rs"]
mod support;

fn files() -> BTreeMap<String, Vec<u8>> {
    let mut f = BTreeMap::new();
    f.insert("pkg/b.txt".to_string(), b"two".to_vec());
    f.insert("pkg/a.txt".to_string(), b"one".to_vec());
    f
}

#[test]
fn zip_is_deterministic_and_round_trips() {
    let f = files();
    let z = package::zip_store(&f).unwrap();
    assert_eq!(z, package::zip_store(&f).unwrap());
    assert_eq!(package::unzip_store(&z).unwrap(), f);
}

#[test]
fn zip_rejects_duplicates_extra_entries_and_tail_data() {
    let f = files();
    let z = package::zip_store(&f).unwrap();
    let mut tail = z.clone();
    tail.extend_from_slice(b"trailing bytes");
    assert!(package::unzip_store(&tail).unwrap_err().contains("canonical"));
    let mut truncated = z.clone();
    truncated.truncate(z.len() - 22);
    assert!(package::unzip_store(&truncated).is_err());
    // A duplicate local entry is rejected before canonical reconstruction.
    let mut dup = Vec::new();
    let first = z.windows(4).position(|w| w == b"PK\x03\x04").unwrap();
    let second = z[first + 4..].windows(4).position(|w| w == b"PK\x03\x04").unwrap() + first + 4;
    dup.extend_from_slice(&z[..second]);
    dup.extend_from_slice(&z[first..second]);
    dup.extend_from_slice(&z[second..]);
    assert!(package::unzip_store(&dup).unwrap_err().contains("duplicate"));
}

#[test]
fn verification_summary_must_be_non_empty_complete_and_all_passing() {
    let abi = json!({"interfaceVersion": 1, "engineVersion": 1, "arities": {"engine_render_png": 3}, "externrefTableLength": 1028});
    let checks = vec![json!({"name": "a", "pass": true}), json!({"name": "b", "pass": true})];
    let good = json!({
        "checks": checks,
        "summary": {"total": 2, "passed": 2, "failed": 0},
        "errors": [],
        "artifacts": {"wasm": {"sha256": "abc"}},
        "abi": {"hasLiteMarker": true},
    });
    assert!(package::assert_verification(&good, b"anything", &abi).is_err()); // hash must match final WASM
    let good2 = json!({
        "checks": checks,
        "summary": {"total": 2, "passed": 2, "failed": 0},
        "errors": [],
        "artifacts": {"wasm": {"sha256": support::digest(b"module")}},
        "abi": {"hasLiteMarker": true},
    });
    assert!(package::assert_verification(&good2, b"module", &abi).is_ok());
    for bad in [
        json!({"checks": [], "summary": {"total": 0, "passed": 0, "failed": 0}, "errors": [], "artifacts": {"wasm": {"sha256": support::digest(b"module")}}, "abi": {"hasLiteMarker": true}}),
        json!({"checks": checks, "summary": {"total": 2, "passed": 1, "failed": 1}, "errors": ["b"], "artifacts": {"wasm": {"sha256": support::digest(b"module")}}, "abi": {"hasLiteMarker": true}}),
        json!({"checks": [json!({"name":"a","pass":true}), json!({"name":"b","pass":false})], "summary": {"total": 2, "passed": 2, "failed": 0}, "errors": [], "artifacts": {"wasm": {"sha256": support::digest(b"module")}}, "abi": {"hasLiteMarker": true}}),
    ] {
        assert!(package::assert_verification(&bad, b"module", &abi).is_err());
    }
}

#[test]
fn kit_recipe_and_resources_are_self_consistent() {
    let compat = kit::load_compat().unwrap();
    let kit_sha = kit::check_kit(&compat).unwrap();
    assert_eq!(kit_sha, compat["kitSha256"].as_str().unwrap());
    assert_eq!(compat["recipeId"], kit::RECIPE_ID);
    let inputs = compat["inputs"].as_array().unwrap();
    assert_eq!(inputs.len(), 2);
    for r in inputs {
        assert_eq!(r["recipeId"], kit::RECIPE_ID);
        assert_eq!(r["post"].as_object().unwrap().len(), 4);
    }
    let sums = fs::read_to_string(kit::resource("fixtures/SHA256SUMS")).unwrap();
    for line in sums.lines() {
        let (h, f) = line.split_once("  ").unwrap();
        assert_eq!(support::digest(&fs::read(kit::resource(&format!("fixtures/{f}"))).unwrap()), h);
    }
    let _: Value = kit::tools_spec().unwrap();
    let _ = kit::kit_dir();
}
