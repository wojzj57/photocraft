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
#[path = "../../src/paths.rs"]
mod paths;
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
    assert_eq!(package::unzip_store_modes(&z).unwrap().0, f);
}

#[test]
fn zip_rejects_duplicates_extra_entries_and_tail_data() {
    let f = files();
    let z = package::zip_store(&f).unwrap();
    let mut tail = z.clone();
    tail.extend_from_slice(b"trailing bytes");
    assert!(package::unzip_store_modes(&tail).unwrap_err().contains("canonical"));
    let mut truncated = z.clone();
    truncated.truncate(z.len() - 22);
    assert!(package::unzip_store_modes(&truncated).is_err());
    // A duplicate local entry is rejected before canonical reconstruction.
    let mut dup = Vec::new();
    let first = z.windows(4).position(|w| w == b"PK\x03\x04").unwrap();
    let second = z[first + 4..].windows(4).position(|w| w == b"PK\x03\x04").unwrap() + first + 4;
    dup.extend_from_slice(&z[..second]);
    dup.extend_from_slice(&z[first..second]);
    dup.extend_from_slice(&z[second..]);
    assert!(package::unzip_store_modes(&dup).unwrap_err().contains("duplicate"));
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
    let contract: Value = serde_json::from_slice(&fs::read(kit::resource("cli/contract.json")).unwrap()).unwrap();
    let checks: Vec<Value> = contract["checks"].as_array().unwrap().iter().map(|n| json!({"name": n, "pass": true})).collect();
    let cases: Vec<Value> =
        contract["negatives"].as_array().unwrap().iter().map(|n| json!({"label": n["label"], "exit": 1, "category": n["category"]})).collect();
    let cli = package::cli_bytes("0.24.6").unwrap();
    let cli_acceptance = json!({
        "schema": 1, "version": "0.24.6", "wasmSha256": hash,
        "entrySha256": support::digest(&cli["photocraft-lite.mjs"]),
        "cmdSha256": support::digest(&cli["photocraft-lite.cmd"]),
        "launcherSha256": support::digest(&cli["photocraft-lite"]),
        "packageJsonSha256": support::digest(&cli["package.json"]),
        "checks": checks,
        "summary": {"total": checks.len(), "passed": checks.len(), "failed": 0},
        "errors": [], "cases": cases,
    });
    assert!(package::assert_cli_acceptance(&cli_acceptance, wasm, "0.24.6").is_ok());
    let mut good = good;
    good["cliAcceptance"] = cli_acceptance.clone();
    let parts = package::ReportParts { manifest: &manifest, zip_hash: "zip", zip_bytes: 1234, version: "0.24.6", compat: &compat, wasm, abi: &abi };
    assert!(package::check_report(&parts, &good).is_ok());

    // A self-consistent report that drops a required check, duplicates another in its place,
    // or forges a successful negative cannot pass on counts alone.
    let mut dropped = good.clone();
    let n = {
        let a = dropped["cliAcceptance"]["checks"].as_array_mut().unwrap();
        a.remove(0);
        a.len()
    };
    let summary = &mut dropped["cliAcceptance"]["summary"];
    summary["total"] = json!(n);
    summary["passed"] = json!(n);
    assert!(package::check_report(&parts, &dropped).unwrap_err().contains("CLI acceptance"));
    let mut duplicate = good.clone();
    let a = duplicate["cliAcceptance"]["checks"].as_array_mut().unwrap();
    a[0] = a[1].clone();
    assert!(package::check_report(&parts, &duplicate).unwrap_err().contains("CLI acceptance"));
    let mut pseudo = good.clone();
    pseudo["cliAcceptance"]["cases"][0]["exit"] = json!(0);
    assert!(package::check_report(&parts, &pseudo).unwrap_err().contains("CLI acceptance"));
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
    assert_eq!(inputs.len(), 5);
    for r in inputs {
        assert_eq!(r["recipeId"], kit::RECIPE_ID);
        assert_eq!(r["front"].as_object().unwrap().len(), 6);
        assert_eq!(r["post"].as_object().unwrap().len(), 4);
        assert_eq!(r["version"], compat["inputsVersion"]);
        assert_eq!(r["id"].as_str().unwrap(), r["id"].as_str().unwrap().trim());
    }
    // The five audited families are distinct by their six-file front image and id; a reused
    // image would make recipe selection ambiguous. Their post images keep the exact
    // io-bytes-v1 shape, and only the two root images differ across the two Fork families.
    let ids: Vec<&str> = inputs.iter().map(|r| r["id"].as_str().unwrap()).collect();
    let sixes: Vec<&str> = inputs.iter().map(|r| r["sixSha256"].as_str().unwrap()).collect();
    for i in 0..inputs.len() {
        for j in (i + 1)..inputs.len() {
            assert_ne!(ids[i], ids[j]);
            assert_ne!(sixes[i], sixes[j]);
        }
    }
    let [official, fork, rgb8, official_rgb8] = [&inputs[0], &inputs[1], &inputs[2], &inputs[3]];
    assert_eq!(rgb8["id"], "fork-0.24.6-rgb8");
    assert_eq!(rgb8["kind"], fork["kind"]);
    assert_eq!(rgb8["lockSha256"], fork["lockSha256"]);
    assert_ne!(rgb8["contentSha256"], fork["contentSha256"]);
    for path in [".cargo/config.toml", "crates/io/Cargo.toml", "crates/io/src/lib.rs", "rust-toolchain.toml"] {
        assert_eq!(rgb8["front"][path], fork["front"][path], "{path} front image changed");
    }
    // The audited toolchain and Cargo config are the same bytes in the official family too.
    for path in [".cargo/config.toml", "rust-toolchain.toml"] {
        assert_eq!(rgb8["front"][path], official["front"][path]);
    }
    for path in ["crates/io/Cargo.toml", "crates/io/src/lib.rs"] {
        assert_eq!(rgb8["post"][path], fork["post"][path], "{path} post image changed");
    }
    for path in ["Cargo.toml", "Cargo.lock"] {
        assert_ne!(rgb8["front"][path], fork["front"][path], "{path} front image did not change");
        assert_ne!(rgb8["post"][path], fork["post"][path], "{path} post image did not change");
    }
    // The fourth family is the official 0.24.6 base plus the local RGB8 crate: relative to
    // official, only root Cargo.toml and Cargo.lock change in the six front and four post
    // images, and the recorded whole-tree content digest differs. The other four front files,
    // the two crates/io post images, the content-independent anchors and the io-bytes-v1
    // adaptation are the official ones. A distinct id/content digest keep the families
    // unambiguous for report/snapshot binding.
    assert_eq!(official_rgb8["id"], "official-0.24.6-rgb8");
    assert_eq!(official_rgb8["kind"], official["kind"]);
    assert_eq!(official_rgb8["lockSha256"], official["lockSha256"]);
    assert_ne!(official_rgb8["contentSha256"], official["contentSha256"]);
    assert_ne!(official_rgb8["contentSha256"], rgb8["contentSha256"]);
    assert_ne!(official_rgb8["sixSha256"], official["sixSha256"]);
    for path in [".cargo/config.toml", "crates/io/Cargo.toml", "crates/io/src/lib.rs", "rust-toolchain.toml"] {
        assert_eq!(official_rgb8["front"][path], official["front"][path], "{path} front image changed");
    }
    for path in ["Cargo.toml", "Cargo.lock"] {
        assert_ne!(official_rgb8["front"][path], official["front"][path], "{path} front image did not change");
        assert_ne!(official_rgb8["post"][path], official["post"][path], "{path} post image did not change");
    }
    for path in ["crates/io/Cargo.toml", "crates/io/src/lib.rs"] {
        assert_eq!(official_rgb8["post"][path], official["post"][path], "{path} post image changed");
    }
    // The approved U or M io pairs must be identified as a whole: the two io front images
    // decide one recipe, never one file from each family. Nothing else is a product marker.
    let official_io = [official["front"]["crates/io/Cargo.toml"].as_str().unwrap(), official["front"]["crates/io/src/lib.rs"].as_str().unwrap()];
    let fork_io = [fork["front"]["crates/io/Cargo.toml"].as_str().unwrap(), fork["front"]["crates/io/src/lib.rs"].as_str().unwrap()];
    assert_eq!(audited_io_family(&official_io), Some("official-0.24.6"));
    assert_eq!(audited_io_family(&fork_io), Some("fork-0.24.6-pre-lite"));
    assert_eq!(audited_io_family(&[official_io[0], fork_io[1]]), None, "a mixed io pair is not an audited recipe");
    assert_eq!(audited_io_family(&[fork_io[0], official_io[1]]), None, "a mixed io pair is not an audited recipe");
    assert_eq!(audited_io_family(&[&"0".repeat(64), &"0".repeat(64)]), None);
    assert_eq!(audited_io_family(&[official_io[0], official_io[0]]), None, "a repeated io blob is not a pair");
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
    // The smoke host owns exactly one mkdtemp root. It must not name a fixed or shared
    // directory, copy the package elsewhere, or depend on 8.3 short names; cleanup and
    // the Windows /s /c quote boundary must stay in the audited resource's bytes.
    let smoke = fs::read_to_string(kit::resource("cli-smoke.mjs")).unwrap();
    assert!(smoke.contains("fs.mkdtempSync(path.join(os.tmpdir(), 'photocraft-lite-cli-smoke-'))"));
    assert_eq!(smoke.matches("mkdtempSync").count(), 1);
    assert!(!smoke.contains("pclite-smoke"));
    assert!(!smoke.contains("%~sI"));
    assert!(!smoke.contains("windowsDir"));
    assert!(smoke.contains("if (cleaned) return;"));
    assert!(smoke.contains("process.on('exit', cleanup)"));
    assert!(smoke.contains("windowsVerbatimArguments: true"));
    assert!(smoke.contains("/d /s /c"));
    let sums = fs::read_to_string(kit::resource("fixtures/SHA256SUMS")).unwrap();
    for line in sums.lines() {
        let (h, f) = line.split_once("  ").unwrap();
        assert_eq!(support::digest(&fs::read(kit::resource(&format!("fixtures/{f}"))).unwrap()), h);
    }
    let _: Value = kit::tools_spec().unwrap();
    let _ = kit::kit_dir();
}

/// Q-03: the third audited family is a real, exact structural entry, not a widened match.
/// Its six front images, four post images, content digest and recipe selection are derived
/// from the same normalized inputs that `--plan` uses; an unknown layout must still fail.
#[test]
fn rgb8_family_is_an_exact_audited_recipe() {
    let compat = kit::load_compat().unwrap();
    let inputs = compat["inputs"].as_array().unwrap();
    assert_eq!(inputs.len(), 5);
    let rgb8 = &inputs[2];
    assert_eq!(rgb8["id"], "fork-0.24.6-rgb8");
    assert_eq!(rgb8["recipeId"], kit::RECIPE_ID);
    assert_eq!(rgb8["kind"], "git-and-snapshot");
    assert_eq!(rgb8["version"], compat["inputsVersion"]);
    assert_eq!(rgb8["lockSha256"], "version-normalized");
    let six = rgb8["sixSha256"].as_str().unwrap();
    let content = rgb8["contentSha256"].as_str().unwrap();
    assert_eq!(six.len(), 64);
    assert_eq!(content.len(), 64);
    assert_eq!(source::recipe(&compat, six, content, "any-lock").unwrap()["id"], rgb8["id"]);
    // A different six-file digest is still an unsupported layout, not a third-family match.
    assert!(source::recipe(&compat, &"0".repeat(64), content, "any-lock").unwrap_err().contains("unsupported source layout"));
    // A non-normalized lock field and a wrong recipe id are still refused for this family.
    let mut wrong = compat.clone();
    wrong["inputs"][2]["recipeId"] = json!("other-recipe");
    assert!(source::recipe(&wrong, six, content, "any-lock").unwrap_err().contains("recipe id mismatch"));
    let mut wrong = compat.clone();
    wrong["inputs"][2]["lockSha256"] = json!("0".repeat(64));
    assert!(source::recipe(&wrong, six, content, "any-lock").unwrap_err().contains("Cargo.lock mismatch"));
    // A snapshot-mode family still requires its recorded whole-tree content digest.
    let mut wrong = compat.clone();
    wrong["inputs"][2]["kind"] = json!("snapshot");
    assert!(source::recipe(&wrong, six, &"0".repeat(64), "any-lock").unwrap_err().contains("snapshot full content mismatch"));
    // Duplicate six-file images would make selection ambiguous.
    let mut wrong = compat.clone();
    wrong["inputs"][1]["sixSha256"] = json!(six);
    assert!(source::recipe(&wrong, six, content, "any-lock").unwrap_err().contains("ambiguous compat recipe"));
    // Declared front/post images are part of the audited recipe data: altering any one of
    // them changes recipeSha256, so a forged entry cannot be blessed by a stale digest.
    let text = fs::read_to_string(kit::resource("compat.toml")).unwrap();
    let front = rgb8["front"]["Cargo.lock"].as_str().unwrap();
    let forged = text.replace(&format!(r#""Cargo.lock" = "{front}""#), &format!(r#""Cargo.lock" = "{}""#, "0".repeat(64)));
    assert_ne!(forged, text);
    assert_ne!(kit::recipe_digest(&forged), compat["recipeSha256"].as_str().unwrap());
    for path in ["Cargo.toml", "Cargo.lock", "crates/io/Cargo.toml", "crates/io/src/lib.rs"] {
        assert_eq!(rgb8["post"][path].as_str().unwrap().len(), 64, "{path} post image");
    }
}

/// Q-04: the fourth family is the official base plus the local RGB8 crate. Its six normalized
/// front images, four adapted post images and three lib.rs anchors are re-derived from the
/// exact locked input bytes, and only root Cargo.toml / Cargo.lock differ from the official
/// six-file front images. A changed or missing anchor, a duplicated summary or a dirty tree
/// must not let a forged entry through.
#[test]
fn official_rgb8_family_is_an_exact_audited_recipe() {
    let compat = kit::load_compat().unwrap();
    let inputs = compat["inputs"].as_array().unwrap();
    assert_eq!(inputs.len(), 5);
    let family = &inputs[3];
    assert_eq!(family["id"], "official-0.24.6-rgb8");
    assert_eq!(family["kind"], "git-and-snapshot");
    assert_eq!(family["recipeId"], kit::RECIPE_ID);
    assert_eq!(family["version"], compat["inputsVersion"]);
    assert_eq!(family["lockSha256"], "version-normalized");
    let six = family["sixSha256"].as_str().unwrap();
    let content = family["contentSha256"].as_str().unwrap();
    assert_eq!(six.len(), 64);
    assert_eq!(content.len(), 64);
    // The official+RGB8 family shares the official six-file front image, so selection must
    // still be unique: a second family with the same six image is refused.
    assert_eq!(source::recipe(&compat, six, content, "any-lock").unwrap()["id"], family["id"]);
    let mut wrong = compat.clone();
    wrong["inputs"][0]["sixSha256"] = json!(six);
    assert!(source::recipe(&wrong, six, content, "any-lock").unwrap_err().contains("ambiguous compat recipe"));
    // Declared front/post images are part of the audited recipe data: altering any one of
    // them changes recipeSha256, so a forged entry cannot be blessed by a stale digest.
    let text = fs::read_to_string(kit::resource("compat.toml")).unwrap();
    for path in ["Cargo.toml", "Cargo.lock", "crates/io/Cargo.toml", "crates/io/src/lib.rs"] {
        let front = family["post"][path].as_str().unwrap();
        assert_eq!(front.len(), 64, "{path} post image");
        let forged = text.replace(&format!(r#""{path}" = "{front}""#), &format!(r#""{path}" = "{}""#, "0".repeat(64)));
        assert_ne!(forged, text, "{path} post image is not declared in compat.toml");
        assert_ne!(kit::recipe_digest(&forged), compat["recipeSha256"].as_str().unwrap(), "{path} post image is not audited");
    }
    // The three exact lib.rs anchors are the same audited bytes as the official family.
    let adapter = fs::read(kit::resource("binding/io-adapter.json")).unwrap();
    let (import, export) = kit::anchor_digests(&serde_json::from_slice(&adapter).unwrap()).unwrap();
    assert_eq!(import, compat["anchorImportSha256"]);
    assert_eq!(export, compat["anchorExportSha256"]);
    let edits = serde_json::from_slice::<Value>(&adapter).unwrap();
    let edit_list = edits["edits"].as_array().unwrap();
    assert_eq!(edit_list.len(), 3);
    let ids: BTreeMap<&str, usize> = edit_list.iter().map(|e| (e["id"].as_str().unwrap(), 1)).collect();
    assert_eq!(ids.len(), 3, "repeated or missing lib.rs anchors");
    assert_eq!(edit_list.iter().filter(|e| e["id"] == "module").count(), 1);
    assert_eq!(edit_list.iter().filter(|e| e["id"] == "import").count(), 1);
    assert_eq!(edit_list.iter().filter(|e| e["id"] == "export").count(), 1);
    // A recipe entry must not carry repeated front/post summaries or repeated resource digests.
    let declared = text.lines().filter(|l| l.starts_with("sixSha256 = ") || l.starts_with("contentSha256 = ") || l.starts_with("recipeSha256 = "));
    let hashes: Vec<&str> = declared.filter_map(|l| l.split(" = ").nth(1)).map(|s| s.trim_matches('"')).collect();
    assert_eq!(hashes.len(), 11, "five six images, five content images and one recipe digest are declared");
    assert_eq!(hashes.iter().collect::<std::collections::BTreeSet<_>>().len(), 11, "a digest is declared twice");
    // A Git source whose tree is dirty cannot be used as the source of an audited family.
    let holder = tempfile::tempdir().unwrap();
    let fixture = holder.path().join("git");
    let files = fixture_git_source(&fixture);
    let items: Vec<support::FileItem> = files.iter().map(|(p, d)| (p.clone(), d.clone(), support::digest(d))).collect();
    let (fixture_six, _) = source::six_sha(&items, FIXTURE_VERSION).unwrap();
    assert_ne!(fixture_six, six, "the synthetic fixture is not the audited family");
    assert!(source::git_tree_digest_items(&fixture).is_ok());
    fs::write(fixture.join("Cargo.lock"), b"dirty").unwrap();
    assert!(source::git_tree_digest_items(&fixture).unwrap_err().contains("not clean"));
}

/// Run `git` in `dir` and return its stdout, with stderr in any failure message.
fn git_bytes(dir: &std::path::Path, args: &[&str]) -> Vec<u8> {
    let out = std::process::Command::new("git").args(["--no-optional-locks", "--no-lazy-fetch", "-C"]).arg(dir).args(args).output().unwrap();
    assert!(out.status.success(), "git {} failed: {}", args.join(" "), String::from_utf8_lossy(&out.stderr));
    out.stdout
}

/// Optional `git show <spec>` bytes: an unrelated host's missing blob is not an error.
fn head_blob(root: &std::path::Path, spec: &str) -> Option<Vec<u8>> {
    std::process::Command::new("git")
        .args(["--no-optional-locks", "--no-lazy-fetch", "-C"])
        .arg(root)
        .args(["show", spec])
        .output()
        .ok()
        .filter(|o| o.status.success())
        .map(|o| o.stdout)
}

/// The only two approved io-file pairs. Each pair is one audited recipe's product-only front
/// images; a mixed pair, a self-certified single blob, a repeated blob or an unknown digest is
/// never a product marker. U and M are traced by their original author and SHA in
/// `packaging/lite/ATTRIBUTION.md`; `compat.toml` records the same digests as front images.
const AUDITED_IO_PAIRS: &[(&str, [&str; 2], [&str; 2])] = &[
    (
        "official-0.24.6",
        ["crates/io/Cargo.toml", "crates/io/src/lib.rs"],
        ["0f671417dc94ddee3874c7faee356608c87d179564a468a172409b46acda82d8", "64c315458d44b46639edd9a31c91343185a6645c3dae9f6654b883ac36b6cb70"],
    ),
    (
        "fork-0.24.6-pre-lite",
        ["crates/io/Cargo.toml", "crates/io/src/lib.rs"],
        ["9a9e68399b1c56cc7b5ebf98639cf0a606486eab543a30a71247818081fdc131", "907eda471499e07341b80515afa9e9463451bd75de4205fd12dcef2b1ab5d3f1"],
    ),
    // The v0.25.0 upstream-plus-Fork tree: the front images of the fifth audited recipe.
    (
        "fork-v0.25.0-upstream-plus-rgb8",
        ["crates/io/Cargo.toml", "crates/io/src/lib.rs"],
        ["b78e45296deff26f92a9a7f41e65b60ce968fc2f7435b1f150498d46b5e6041e", "7d1ed803084549d2c64fdb5bbde6d45a16fa9ba9dbb74d044473be10c3c447b4"],
    ),
];

/// Recognise exactly one whole, matching io pair from the audited recipe data. No single blob,
/// no mix of the two approved pairs, and no digest that a kit/resource file could attest.
fn audited_io_family(digests: &[&str; 2]) -> Option<&'static str> {
    let compat = kit::load_compat().ok()?;
    let inputs = compat["inputs"].as_array()?;
    let mut found: Vec<&'static str> = Vec::new();
    for (id, paths, expected) in AUDITED_IO_PAIRS {
        if digests[0] == expected[0]
            && digests[1] == expected[1]
            && inputs.iter().any(|r| r["id"] == *id && r["front"][paths[0]] == expected[0] && r["front"][paths[1]] == expected[1])
        {
            found.push(id);
        }
    }
    if found.len() == 1 { Some(found[0]) } else { None }
}

const AUDITED_PRODUCT_BLOBS: &[(&str, &str)] = &[
    ("crates/io/Cargo.toml", "b78e45296deff26f92a9a7f41e65b60ce968fc2f7435b1f150498d46b5e6041e"),
    ("crates/io/src/lib.rs", "7d1ed803084549d2c64fdb5bbde6d45a16fa9ba9dbb74d044473be10c3c447b4"),
];

/// The independently audited product identity: these two front-image blobs are recorded in
/// `compat.toml`'s fork family and are product-only source files, not kit resources or host
/// lock files. A marker is called on every candidate root with the root's own `head_blob`;
/// the same conditions decide whether the product-tree assertions must execute.
fn audited_product_marker(root: &std::path::Path, head: &str, compat: &Value) -> bool {
    let Some(family) = compat["inputs"].as_array() else {
        return false;
    };
    let mut digests = Vec::new();
    for (path, digest) in AUDITED_PRODUCT_BLOBS {
        let recorded = family.iter().any(|r| r["front"][*path] == *digest);
        let Some(data) = head_blob(root, &format!("{head}:{path}")) else {
            return false;
        };
        if !recorded || support::digest(&data) != *digest {
            return false;
        }
        digests.push(support::digest(&data));
    }
    // Whole-pair identification: the two product-only blobs must belong to one audited
    // recipe, and must not be the same digest repeated or a self-attested kit resource.
    let pair = [digests[0].as_str(), digests[1].as_str()];
    audited_io_family(&pair).is_some() && pair[0] != pair[1]
}

/// Is `root` really the product tree this kit was built from? An unrelated Git project can
/// also have `.git`, `Cargo.toml`, `Cargo.lock`, or commit a copy of the kit. Require the Git
/// top level, a concrete HEAD and the audited six-file front image from HEAD blobs. Only
/// read-only `git` commands are used.
fn product_tree(root: &std::path::Path) -> Option<(String, Vec<support::FileItem>)> {
    if !root.join(".git").exists() {
        return None;
    }
    let top = String::from_utf8(git_bytes(root, &["rev-parse", "--show-toplevel"])).ok()?;
    // Git prints its top level with the drive/directory case it was invoked with,
    // while `absolute()` keeps the caller's spelling. On Windows these can differ
    // in case and separator without being different directories; canonicalize
    // both (read-only) before comparing, and keep the exact top-level check.
    let same_top = std::fs::canonicalize(top.trim()).ok()? == std::fs::canonicalize(support::absolute(root).ok()?).ok()?;
    if !same_top {
        return None;
    }
    let head = String::from_utf8(git_bytes(root, &["rev-parse", "HEAD"])).ok()?;
    let head = head.trim();
    if head.len() != 40 || !head.bytes().all(|b| b.is_ascii_hexdigit()) {
        return None;
    }
    let show = |p: &str| head_blob(root, &format!("{head}:{p}"));
    let mut items: Vec<support::FileItem> = Vec::new();
    for p in [".cargo/config.toml", "Cargo.lock", "Cargo.toml", "crates/io/Cargo.toml", "crates/io/src/lib.rs", "rust-toolchain.toml"] {
        let data = show(p)?;
        items.push((p.to_string(), data.clone(), support::digest(&data)));
    }
    let version = source::toml_version_bytes(&items.iter().find(|(p, _, _)| p == "Cargo.toml")?.1).ok()?;
    let (six, _) = source::six_sha(&items, &version).ok()?;
    let compat = kit::load_compat().ok()?;
    if !compat["inputs"].as_array()?.iter().any(|r| r["sixSha256"] == six) {
        return None;
    }
    Some((version, items))
}

/// Concrete HEAD of a Git root, or an empty string when there is no top-level `.git` or the
/// HEAD is not a concrete sha. The marker and the product-tree probe must see the same HEAD.
fn concrete_head(root: &std::path::Path) -> String {
    if !root.join(".git").exists() {
        return String::new();
    }
    let head = String::from_utf8_lossy(&git_bytes(root, &["rev-parse", "HEAD"])).trim().to_string();
    if head.len() == 40 && head.bytes().all(|b| b.is_ascii_hexdigit()) { head } else { String::new() }
}

/// Assert the product-tree identity and return its version and six-file front image. The
/// audited marker requires the assertions to run in the real product tree; every built-in
/// negative goes through the same marker decision and the same `product_tree` call, so a
/// regression that returns early cannot pass silently in either direction.
fn assert_product_tree(root: &std::path::Path, head: &str, compat: &Value) -> Option<(String, Vec<support::FileItem>)> {
    let product = audited_product_marker(root, head, compat);
    let recognised = product_tree(root);
    assert_eq!(product, recognised.is_some(), "the audited product marker and product_tree disagree for {}", root.display());
    recognised
}

const FIXTURE_VERSION: &str = "0.24.6";

/// A minimal six-file Git source, built only from the kit's audited Cargo config front image
/// and small synthetic LF text. No product checkout, host layout, external path or second
/// `cargo test` is involved. Its version-normalized six-file image is computable, so the
/// same `plan` code path can be exercised with a recipe entry derived from that image.
fn fixture_git_source(root: &std::path::Path) -> Vec<(String, Vec<u8>)> {
    fs::create_dir_all(root).unwrap();
    git_bytes(root, &["init", "-q"]);
    git_bytes(root, &["config", "user.name", "Portable Kit Test"]);
    git_bytes(root, &["config", "user.email", "kit-test@example.invalid"]);
    let files: Vec<(String, Vec<u8>)> = vec![
        (".cargo/config.toml".into(), fs::read(kit::resource("binding/cargo-config.toml")).unwrap()),
        ("Cargo.lock".into(), format!("[[package]]\nname = \"fixture-local\"\nversion = \"{FIXTURE_VERSION}\"\n\n[[package]]\nname = \"fixture-registry\"\nversion = \"1.0.0\"\nsource = \"registry+https://example.invalid/index\"\n").into_bytes()),
        ("Cargo.toml".into(), format!("[workspace.package]\nversion = \"{FIXTURE_VERSION}\"\n").into_bytes()),
        ("crates/io/Cargo.toml".into(), b"[package]\nname = \"fixture-io\"\n".to_vec()),
        ("crates/io/src/lib.rs".into(), b"pub fn fixture() {}\n".to_vec()),
        ("rust-toolchain.toml".into(), b"[toolchain]\nchannel = \"1.100.0\"\n".to_vec()),
    ];
    for (p, data) in &files {
        let dest = root.join(p);
        fs::create_dir_all(dest.parent().unwrap()).unwrap();
        fs::write(&dest, data).unwrap();
    }
    git_bytes(root, &["add", "-A"]);
    git_bytes(root, &["commit", "-q", "-m", "self-contained front image"]);
    files
}

/// A `compat` whose first recipe entry matches the fixture's six-file image. Everything else,
/// including the kit digest, recipe id and product baselines, stays exactly as audited.
fn fixture_compat(compat: &Value, items: &[support::FileItem]) -> Value {
    let (six, _) = source::six_sha(items, FIXTURE_VERSION).unwrap();
    let mut out = compat.clone();
    out["inputs"][0]["sixSha256"] = json!(six);
    let only: Vec<Value> = vec![out["inputs"][0].clone()];
    out["inputs"] = json!(only);
    out
}

fn git_status(root: &std::path::Path) -> Vec<u8> {
    git_bytes(root, &["status", "--porcelain=v1", "--untracked-files=all"])
}

/// The Git `--plan` contract: HEAD-tree blobs, not a CRLF-converted worktree or a plain
/// snapshot, and no source writes. `compat` matches this fixture's audited six-file image.
fn assert_git_plan_contract(fixture: &std::path::Path, compat: &Value, temp: &std::path::Path) -> Vec<u8> {
    let (_, _, content, items) = source::git_tree_digest_items(fixture).unwrap();
    let head_lock = items.iter().find(|(p, _, _)| p == "Cargo.lock").unwrap().1.clone();
    let fixture_compat = fixture_compat(compat, &items);
    let before = git_status(fixture);
    assert!(before.is_empty());
    let checkout = temp.join("checkout");
    assert!(std::process::Command::new("git").args(["clone", "-q", "--depth", "1", "--no-checkout"]).arg(fixture).arg(&checkout).status().unwrap().success());
    assert!(std::process::Command::new("git").args(["-C"]).arg(&checkout).args(["config", "core.autocrlf", "true"]).status().unwrap().success());
    assert!(std::process::Command::new("git").args(["-C"]).arg(&checkout).args(["checkout", "HEAD", "--", "."]).status().unwrap().success());
    assert!(git_status(&checkout).is_empty(), "CRLF worktree is not a clean checkout");
    let crlf_lock = fs::read(checkout.join("Cargo.lock")).unwrap();
    assert!(crlf_lock.windows(2).any(|w| w == b"\r\n"));
    assert_ne!(crlf_lock, head_lock);
    let (_, _, crlf_content, crlf_items) = source::git_tree_digest_items(&checkout).unwrap();
    assert_eq!(crlf_items.iter().find(|(p, _, _)| p == "Cargo.lock").unwrap().1, head_lock);
    assert_eq!(crlf_content, content);
    let (six, _) = source::six_sha(&crlf_items, FIXTURE_VERSION).unwrap();
    let plan = source::plan(&checkout, std::path::Path::new("."), &fixture_compat).unwrap();
    assert_eq!(plan["kit"], compat["kitSha256"]);
    assert_eq!(plan["recipeId"], kit::RECIPE_ID);
    assert_eq!(plan["writes"], json!([]));
    assert_eq!(plan["publishes"], json!([]));
    assert_eq!(plan["dry_run"], true);
    assert_eq!(plan["version"], FIXTURE_VERSION);
    assert_eq!(plan["recipe"]["sixSha256"], six);
    assert_eq!(plan["source"], json!(checkout.to_string_lossy()));
    assert_eq!(git_status(&checkout), Vec::<u8>::new());
    // A dirty Git tree is refused even when its worktree bytes are otherwise readable.
    fs::write(checkout.join("Cargo.lock"), b"dirty").unwrap();
    assert!(source::git_tree_digest_items(&checkout).unwrap_err().contains("not clean"));
    assert!(source::plan(&checkout, std::path::Path::new("."), &fixture_compat).unwrap_err().contains("not clean"));
    // A plain snapshot keeps its exact on-disk bytes: CRLF bytes are not silently fixed.
    let snapshot = temp.join("snapshot");
    for (p, data, _) in &items {
        let dest = snapshot.join(p);
        fs::create_dir_all(dest.parent().unwrap()).unwrap();
        fs::write(&dest, if p == "Cargo.lock" { &crlf_lock } else { data }).unwrap();
    }
    assert!(source::plan(&snapshot, std::path::Path::new("."), &fixture_compat).is_err(), "a plain snapshot still reads exact worktree bytes");
    // The same structure at another patch version gives the same normalized image; the real
    // version and exact LF bytes come from the snapshot, not from the Git HEAD tree.
    for (p, data, _) in &items {
        if p == "Cargo.toml" || p == "Cargo.lock" {
            let text = String::from_utf8(data.clone()).unwrap().replace(&format!("version = \"{FIXTURE_VERSION}\"\n"), "version = \"0.24.7\"\n");
            fs::write(snapshot.join(p), text).unwrap();
        }
    }
    let snap_plan = source::plan(&snapshot, std::path::Path::new("."), &fixture_compat).unwrap();
    assert_eq!(snap_plan["version"], "0.24.7");
    assert_eq!(snap_plan["recipe"]["sixSha256"], six);
    assert_eq!(git_status(fixture), before, "plan wrote to its Git source");
    head_lock
}

/// The portable regression always runs on a self-contained fixture, including an independent
/// kit copy inside a README-only Git host. No parent checkout is assumed.
#[test]
fn git_plan_matches_head_blobs_and_snapshot_plan_keeps_worktree_bytes() {
    let compat = kit::load_compat().unwrap();
    let temp = std::env::temp_dir().join(format!("photocraft-lite-plan-it-{}", std::process::id()));
    let _ = fs::remove_dir_all(&temp);
    fs::create_dir_all(&temp).unwrap();
    let host = temp.join("host");
    fs::create_dir_all(&host).unwrap();
    git_bytes(&host, &["init", "-q"]);
    git_bytes(&host, &["config", "user.name", "Portable Kit Test"]);
    git_bytes(&host, &["config", "user.email", "kit-test@example.invalid"]);
    fs::write(host.join("README.md"), b"# README-only host\n").unwrap();
    git_bytes(&host, &["add", "README.md"]);
    git_bytes(&host, &["commit", "-q", "-m", "README-only host"]);
    let fixture = host.join("packaging/lite/fixture");
    let files = fixture_git_source(&fixture);
    let items: Vec<support::FileItem> = files.iter().map(|(p, d)| (p.clone(), d.clone(), support::digest(d))).collect();
    assert_eq!(source::six_sha(&items, FIXTURE_VERSION).unwrap().0, fixture_compat(&compat, &items)["inputs"][0]["sixSha256"]);
    assert!(product_tree(&host).is_none(), "a README-only host is not the product tree");
    let held = assert_git_plan_contract(&fixture, &compat, &temp);
    assert_eq!(held, fs::read(fixture.join("Cargo.lock")).unwrap());
    fs::remove_dir_all(temp).unwrap();
}

/// The product-tree probe must reject a README-only Git host, an unrelated Rust host with
/// `Cargo.toml`/`Cargo.lock`, and one that committed a copy of the kit. In the real product
/// tree the probe succeeds and the product-specific assertions actually execute.
#[test]
fn product_tree_probe_rejects_unrelated_git_hosts_and_runs_in_the_product_tree() {
    let compat = kit::load_compat().unwrap();
    let temp = std::env::temp_dir().join(format!("photocraft-lite-probe-it-{}", std::process::id()));
    let _ = fs::remove_dir_all(&temp);
    fs::create_dir_all(&temp).unwrap();
    // Graded negatives: no Rust files, a Rust root with an untracked kit, only the root lock
    // committed, the minimal false-positive pair (root lock plus compat.toml), and two hosts
    // that committed every kit byte (at the product path and at a different path). Each goes
    // through the same marker decision and the same product-tree assertion as the real root.
    for (name, rust_host, commits) in [
        ("readme", false, &[][..]),
        ("rust-host", true, &[][..]),
        ("rust-lock-head", true, &["Cargo.lock"][..]),
        ("rust-compat-min", true, &["Cargo.lock", "packaging/lite/compat.toml"][..]),
        ("kit-copy-host", true, &["packaging"][..]),
        ("kit-copy-tools-host", true, &["tools"][..]),
    ] {
        let host = temp.join(name);
        fs::create_dir_all(&host).unwrap();
        git_bytes(&host, &["init", "-q"]);
        git_bytes(&host, &["config", "user.name", "Portable Kit Test"]);
        git_bytes(&host, &["config", "user.email", "kit-test@example.invalid"]);
        fs::write(host.join("README.md"), b"# Unrelated host\n").unwrap();
        if rust_host {
            fs::write(host.join("Cargo.toml"), b"[workspace.package]\nversion = \"9.9.9\"\n").unwrap();
            fs::write(host.join("Cargo.lock"), b"[[package]]\nname = \"host\"\nversion = \"9.9.9\"\n").unwrap();
        }
        if commits.contains(&"packaging") || commits.contains(&"tools") {
            let sub = if commits.contains(&"tools") { "tools/lite" } else { "packaging/lite" };
            for file in kit::KIT_FILES {
                let dest = host.join(sub).join(file);
                fs::create_dir_all(dest.parent().unwrap()).unwrap();
                fs::write(dest, fs::read(kit::resource(file)).unwrap()).unwrap();
            }
        }
        git_bytes(&host, &["add", "-A"]);
        for spec in commits {
            if *spec == "packaging" {
                git_bytes(&host, &["add", "-f", "packaging/lite"]);
            } else if *spec == "tools" {
                git_bytes(&host, &["add", "-f", "tools/lite"]);
            }
        }
        git_bytes(&host, &["commit", "-q", "-m", "unrelated host"]);
        let head = concrete_head(&host);
        assert!(!audited_product_marker(&host, &head, &compat), "{name} has the audited product blobs");
        assert!(assert_product_tree(&host, &head, &compat).is_none(), "{name} was mistaken for the product tree");
    }
    let root = kit::kit_dir().join("../..");
    let head = concrete_head(&root);
    if let Some((version, items)) = assert_product_tree(&root, &head, &compat) {
        let (six, _) = source::six_sha(&items, &version).unwrap();
        let before = git_status(&root);
        // A clean product checkout can actually run `--plan`; a tree with local edits is
        // expected to be refused, which is the dirty-tree guard rather than a skip.
        if before.is_empty() {
            let plan = source::plan(&root, std::path::Path::new("."), &compat).unwrap();
            assert_eq!(plan["kit"], compat["kitSha256"]);
            assert_eq!(plan["recipe"]["sixSha256"], six);
            assert_eq!(plan["version"], version);
            assert_eq!(plan["writes"], json!([]));
            assert_eq!(plan["dry_run"], true);
            eprintln!("product-tree plan assertions executed: {version} / {six}");
        } else {
            assert!(source::plan(&root, std::path::Path::new("."), &compat).unwrap_err().contains("not clean"));
            eprintln!("product-tree dirty-tree assertion executed: {version} / {six}");
        }
        assert_eq!(git_status(&root), before, "the probe did not write to the product tree");
    } else {
        eprintln!("product-tree-only assertions skipped: {} is not the audited product tree", root.display());
    }
    fs::remove_dir_all(temp).unwrap();
}

/// The private-work-area contract: fresh 16-byte system entropy on every attempt, a hard
/// failure when entropy fails or the small upper bound is exhausted, and exclusive creation
/// with cleanup. The entropy function is injectable, so no real system entropy failure is
/// needed. No product source, machine-specific path or `cargo` recursion is involved.
#[test]
fn private_work_area_uses_fresh_entropy_and_bounded_exclusive_attempts() {
    // An atomic exclusive TempDir held to the end of the test: no predictable shared path
    // is removed and no other test's directory can be touched.
    let holder = tempfile::tempdir().unwrap();
    let temp = holder.path().to_path_buf();
    let mut entropy_calls = 0;
    let area = support::private_work_area(&temp, |bytes: &mut [u8]| {
        entropy_calls += 1;
        assert_eq!(bytes.len(), 16);
        for (i, b) in bytes.iter_mut().enumerate() {
            *b = (i + entropy_calls) as u8;
        }
        bytes[0] = 200;
        Ok(())
    })
    .unwrap();
    assert_eq!(entropy_calls, 1);
    assert_eq!(area.1.len(), 1);
    let name = area.0.path().file_name().unwrap().to_string_lossy().to_string();
    assert!(name.starts_with(&area.1[0]));
    assert_eq!(name.len(), area.1[0].len());
    assert_eq!(support::hex(&[0, 1, 15, 16, 255]), "00010f10ff");

    // Entropy failure is a hard failure: no fallback, no directory created.
    let err = support::private_work_area(&temp, |_| Err("entropy unavailable".into())).unwrap_err();
    assert!(err.0.contains("entropy unavailable"));
    assert!(!err.1);
    assert_eq!(fs::read_dir(&temp).unwrap().count(), 1);

    // Pre-create every possible prefix so each attempt is a collision. Each attempt must
    // take fresh entropy, and the total attempt count is exactly the explicit upper bound.
    let coll = temp.join("collisions");
    fs::create_dir_all(&coll).unwrap();
    let mut seen = Vec::new();
    let mut calls = 0;
    let err = support::private_work_area(&coll, |bytes: &mut [u8]| {
        calls += 1;
        for (i, b) in bytes.iter_mut().enumerate() {
            *b = (i + calls) as u8;
        }
        seen.push(support::hex(bytes));
        let mut fixed = [0u8; 16];
        fixed.copy_from_slice(bytes);
        // Expected spelling is built independently of the implementation under test, so
        // the collision is not just the function comparing with itself.
        let expected = if cfg!(windows) { format!(".pc-{}", support::hex(&fixed)) } else { format!(".photocraft-lite-work-{}-", support::hex(&fixed)) };
        assert_eq!(expected, support::work_prefix(&fixed));
        fs::create_dir_all(coll.join(expected)).unwrap();
        Ok(())
    })
    .unwrap_err();
    assert_eq!(calls, support::WORK_ATTEMPTS);
    assert_eq!(seen.len(), calls);
    let unique: std::collections::BTreeSet<_> = seen.iter().collect();
    assert_eq!(unique.len(), calls, "collisions must take fresh entropy each time");
    assert!(err.0.contains("exhausted"));
    assert!(!err.1, "exhaustion must not be swallowed by the system-temp fallback");
    assert_eq!(fs::read_dir(&coll).unwrap().count(), calls);

    // Concurrent exclusive creation of distinct prefixes leaves no residue after cleanup.
    let con = temp.join("concurrent");
    fs::create_dir_all(&con).unwrap();
    let handles: Vec<_> = (0..8)
        .map(|n| {
            let parent = con.clone();
            std::thread::spawn(move || {
                let a = support::private_work_area(&parent, move |bytes: &mut [u8]| {
                    bytes.fill(n);
                    Ok(())
                })
                .unwrap();
                assert_eq!(a.1.len(), 1);
                assert!(a.0.path().exists());
                a.0.path().file_name().unwrap().to_string_lossy().to_string()
            })
        })
        .collect();
    let names: Vec<_> = handles.into_iter().map(|h| h.join().unwrap()).collect();
    assert_eq!(names.iter().collect::<std::collections::BTreeSet<_>>().len(), names.len());
    assert_eq!(fs::read_dir(&con).unwrap().count(), 0, "TempDir cleanup left a residue");
    // A distinct entropy source gives a distinct prefix, so no hidden single-prefix retry.
    let one = support::private_work_area(&temp, |bytes: &mut [u8]| {
        bytes.fill(1);
        Ok(())
    })
    .unwrap();
    let two = support::private_work_area(&temp, |bytes: &mut [u8]| {
        bytes.fill(2);
        Ok(())
    })
    .unwrap();
    assert_ne!(one.1, two.1);
    drop(holder);
}

/// A Windows LINK LNK1104 regression: a local single-variable fixture with this MSVC
/// linker measured LNK1104 for a readable input `.rlib` at an unprefixed absolute path of
/// 260 UTF-16 code units or more. Reconstruct two neutral 97- and 88-unit parent paths
/// (no machine-specific spelling), concatenate the exact relative library path with the
/// old and the actual new prefix, and measure the resulting Windows 271 -> 252 and
/// 262 -> 243 depths. All platforms keep the same content and 16 entropy bytes.
#[test]
fn windows_work_prefix_keeps_known_deep_paths_below_the_link_limit() {
    let utf16 = |s: &str| s.encode_utf16().count();
    let entropy = [0u8; 16];
    let hex = support::hex(&entropy);
    let old_prefix = format!(".photocraft-lite-work-{hex}-");
    let new_prefix = support::work_prefix(&entropy);
    assert_eq!(utf16(&old_prefix), 55);
    assert_eq!(utf16(&hex), 32, "16 entropy bytes are kept on every platform");
    // The 16-byte hex is a suffix on Windows and an interior segment on other platforms,
    // where the original descriptive name keeps its trailing hyphen.
    if cfg!(windows) {
        assert!(new_prefix.ends_with(&hex), "the 16-byte hex suffix is preserved");
    } else {
        assert!(new_prefix.contains(&format!("{hex}-")), "the 16-byte hex segment is preserved");
    }
    assert_eq!(new_prefix.matches(&hex).count(), 1, "the entropy hex appears exactly once");
    if cfg!(windows) {
        assert_eq!(new_prefix, format!(".pc-{hex}"));
        assert!(new_prefix.starts_with(".pc-"));
        assert_eq!(utf16(&new_prefix), 36);
    } else {
        assert_eq!(new_prefix, old_prefix);
        assert!(new_prefix.starts_with(".photocraft-lite-work-"));
    }
    let mut other = [0u8; 16];
    other[15] = 1;
    assert_ne!(new_prefix, support::work_prefix(&other), "distinct entropy gives a distinct prefix");
    assert_eq!(support::hex(&[0, 1, 15, 16, 255]), "00010f10ff");

    // Neutral, non-machine parent spellings of exactly 97 and 88 UTF-16 code units. The
    // non-ASCII component also checks that the measurement is code units, not bytes.
    let unit = |n: usize| "x".repeat(n);
    let p97 = format!(r"C:\neutral\{}\{}", unit(73), "案".repeat(12));
    let p88 = format!(r"C:\neutral\{}\{}", unit(73), "案".repeat(3));
    assert_eq!(utf16(&p97), 97);
    assert_eq!(utf16(&p88), 88);
    assert_eq!(utf16(&p97), p97.chars().count(), "each indexed glyph is one UTF-16 code unit");
    assert!(p97.len() > utf16(&p97), "the non-ASCII component makes byte length larger");
    let rel = "target/lite/build/wasm-bindgen-macro-support/1edbdffdf4049f26/out/libwasm_bindgen_macro_support-1edbdffdf4049f26.rlib";
    let join = |parent: &str, prefix: &str| format!(r"{parent}\{prefix}\{}", rel.replace('/', "\\"));
    assert_eq!(utf16(&join(&p97, &old_prefix)), 271);
    assert_eq!(utf16(&join(&p88, &old_prefix)), 262);
    let d97 = utf16(&join(&p97, &new_prefix));
    let d88 = utf16(&join(&p88, &new_prefix));
    if cfg!(windows) {
        assert_eq!(d97, 252);
        assert_eq!(d88, 243);
        assert!(d97 < 260);
        assert!(d88 < 260);
    } else {
        assert_eq!(d97, 271);
        assert_eq!(d88, 262);
    }
    // Same content on all platforms: only the prefix spelling differs on Windows.
    assert_eq!(join(&p97, &new_prefix).replace(&new_prefix, &old_prefix), join(&p97, &old_prefix));

    // Real private_work_area filename, isolation and cleanup with an atomic exclusive
    // TempDir held to the end of the test; no predictable shared path is removed.
    let holder = tempfile::tempdir().unwrap();
    let temp = holder.path().to_path_buf();
    let mut entropy_calls = 0;
    let area = support::private_work_area(&temp, |bytes: &mut [u8]| {
        entropy_calls += 1;
        bytes.fill(entropy_calls);
        Ok(())
    })
    .unwrap();
    assert_eq!(entropy_calls, 1);
    assert_eq!(area.1.len(), 1);
    assert_eq!(area.1[0], support::work_prefix(&[1u8; 16]));
    let name = area.0.path().file_name().unwrap().to_string_lossy().to_string();
    assert_eq!(name, area.1[0], "rand_bytes(0) leaves the prefix as the whole name");
    assert_eq!(area.0.path().parent().unwrap(), temp.as_path(), "work area stays under its parent");
    assert!(area.0.path().is_dir());
    drop(area);
    assert_eq!(fs::read_dir(&temp).unwrap().count(), 0, "TempDir cleanup left a residue");
    drop(holder);
}

#[test]
fn build_path_protection_scanner_and_config_are_self_contained() {
    paths::self_test();
    let temp = std::env::temp_dir().join(format!("photocraft-lite-paths-it-{}", std::process::id()));
    let _ = fs::remove_dir_all(&temp);
    fs::create_dir_all(&temp).unwrap();
    paths::preflight_self_test(&temp);
    fs::remove_dir_all(temp).unwrap();
    assert!(kit::KIT_FILES.contains(&"src/paths.rs"));
}
