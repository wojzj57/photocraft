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

/// Q-01: a declared recipe/anchor digest is a recomputed value, not an unchecked record.
#[test]
fn recipe_and_anchor_digests_are_recomputed_and_tampering_is_rejected() {
    let compat = kit::load_compat().unwrap();
    let text = fs::read_to_string(kit::resource("compat.toml")).unwrap();
    assert_eq!(kit::recipe_digest(&text), compat["recipeSha256"].as_str().unwrap());
    let adapter: Value = serde_json::from_slice(&fs::read(kit::resource("binding/io-adapter.json")).unwrap()).unwrap();
    let (import, export) = kit::anchor_digests(&adapter).unwrap();
    assert_eq!(import, compat["anchorImportSha256"].as_str().unwrap());
    assert_eq!(export, compat["anchorExportSha256"].as_str().unwrap());
    assert_eq!(
        import,
        support::digest(adapter["edits"].as_array().unwrap().iter().find(|e| e["id"] == "import").unwrap()["before"].as_str().unwrap().as_bytes())
    );
    // Changing the audited recipe data alone changes the recomputed digest.
    let changed = text.replace("inputsVersion = \"0.24.6\"", "inputsVersion = \"9.9.9\"");
    assert_ne!(kit::recipe_digest(&changed), compat["recipeSha256"].as_str().unwrap());
    let mut bad = adapter.clone();
    bad["edits"].as_array_mut().unwrap().iter_mut().find(|e| e["id"] == "import").unwrap()["before"] = json!("fn other(\n");
    assert_eq!(kit::anchor_digests(&bad).unwrap().0, support::digest(b"fn other(\n"));
    assert_ne!(kit::anchor_digests(&bad).unwrap().0, import);
}

/// Q-02: a report whose WASM hashes are mutually consistent but differ from the real ZIP WASM
/// must fail; the same failure covers a forged byte length or ABI.
#[test]
fn report_must_match_real_wasm_hash_length_and_abi() {
    let compat = kit::load_compat().unwrap();
    let wasm = b"real module bytes";
    let hash = support::digest(wasm);
    let abi = json!({"interfaceVersion": 1, "engineVersion": 1, "arities": {"engine_render_png": 3}, "externrefTableLength": 1028, "exportCount": 18});
    let manifest = json!({"source": {"commit": null, "tree": null, "recipeId": "io-bytes-v1"}, "packager": {"kitSha256": compat["kitSha256"], "recipeId": compat["recipeId"], "recipeSha256": compat["recipeSha256"]}});
    let good = json!({
        "version": "0.24.6", "head": null, "tree": null,
        "zip": {"sha256": "zip", "bytes": 1234},
        "finalWasm": {"sha256": hash, "bytes": wasm.len()},
        "abi": abi,
        "source": manifest["source"], "packager": manifest["packager"],
        "verification": {
            "checks": [{"name": "a", "pass": true}],
            "summary": {"total": 1, "passed": 1, "failed": 0}, "errors": [],
            "artifacts": {"wasm": {"sha256": hash, "bytes": wasm.len()}},
            "abi": {"hasLiteMarker": true}
        }
    });
    let parts = package::ReportParts { manifest: &manifest, zip_hash: "zip", zip_bytes: 1234, version: "0.24.6", compat: &compat, wasm, abi: &abi };
    assert!(package::check_report(&parts, &good).is_ok());
    let forged = "a".repeat(64);
    let mut self_consistent = good.clone();
    self_consistent["acceptance"]["sizes"]["final"] = json!({"sha256": forged.clone()});
    for path in ["/finalWasm/sha256", "/verification/artifacts/wasm/sha256", "/acceptance/sizes/final/sha256"] {
        let mut node = &mut self_consistent;
        for seg in path.trim_start_matches('/').split('/') {
            node = node.get_mut(seg).unwrap();
        }
        *node = json!(forged);
    }
    let err = package::check_report(&parts, &self_consistent).unwrap_err();
    assert!(err.contains("final module") || err.contains("package WASM"), "{err}");
    let mut wrong_len = good.clone();
    wrong_len["finalWasm"]["bytes"] = json!(wasm.len() + 1);
    assert!(package::check_report(&parts, &wrong_len).unwrap_err().contains("byte length"));
    let mut wrong_abi = good.clone();
    wrong_abi["abi"]["exportCount"] = json!(17);
    assert!(package::check_report(&parts, &wrong_abi).unwrap_err().contains("report ABI"));
    let mut wrong_recipe = good.clone();
    wrong_recipe["packager"]["recipeSha256"] = json!("0".repeat(64));
    assert!(package::check_report(&parts, &wrong_recipe).unwrap_err().contains("disagrees with manifest"));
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
    // The kit must carry the audited `.cargo/config.toml` bytes: strict report checking
    // without --source needs them even from a clean cwd with no parent Cargo config.
    let front = compat["inputs"].as_array().unwrap().iter().find_map(|r| r["front"][".cargo/config.toml"].as_str()).unwrap();
    assert_eq!(support::digest(&fs::read(kit::resource("binding/cargo-config.toml")).unwrap()), front);
    // The copied kit carries its own formatting configuration as exact LF bytes. Never
    // read a file above the kit: an independent copy has no parent project to inherit from.
    assert_eq!(
        fs::read(kit::resource("rustfmt.toml")).unwrap(),
        b"# Same style as the other craft apps (EffectCraft, FilmCraft): wide lines, compact small items.\nmax_width = 160\nuse_small_heuristics = \"Max\"\n"
    );
    assert!(kit::KIT_FILES.contains(&"rustfmt.toml"));
    assert!(kit::KIT_FILES.contains(&"binding/cargo-config.toml"));
    let sums = fs::read_to_string(kit::resource("fixtures/SHA256SUMS")).unwrap();
    for line in sums.lines() {
        let (h, f) = line.split_once("  ").unwrap();
        assert_eq!(support::digest(&fs::read(kit::resource(&format!("fixtures/{f}"))).unwrap()), h);
    }
    let _: Value = kit::tools_spec().unwrap();
    let _ = kit::kit_dir();
}
