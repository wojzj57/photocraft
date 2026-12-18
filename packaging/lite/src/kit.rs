//! The tool's own resource whitelist, fixed versions and compatibility recipes.

use std::fs;
use std::path::PathBuf;

use serde_json::{Value, json};

use crate::support::{digest, read};

pub const RUST_VERSION: &str = "1.100.0";
pub const WASM_BINDGEN_VERSION: &str = "0.2.130";
pub const WASM_OPT_VERSION: &str = "version 123";
pub const NODE_MIN_VERSION: u64 = 22;
pub const GIT_MIN_VERSION: (u64, u64) = (2, 40);
pub const OUT_NAME: &str = "ag-psd-photocraft";
pub const RECIPE_ID: &str = "io-bytes-v1";

/// Every file that makes up the kit. `kitSha256` hashes exactly these paths, in this order.
/// Build results, host caches, hidden editor files and the digest field itself never enter it.
pub const KIT_FILES: &[&str] = &[
    ".gitattributes",
    "Cargo.toml",
    "Cargo.lock",
    "NOTICE",
    "ATTRIBUTION.md",
    "LICENSE-MIT",
    "LICENSE-APACHE",
    "README.md",
    "compat.toml",
    "tools.toml",
    "abi.mjs",
    "compress.mjs",
    "verify.mjs",
    "cli-smoke.mjs",
    "cli/photocraft-lite.mjs",
    "cli/photocraft-lite.cmd",
    "cli/photocraft-lite",
    "cli/package.tpl.json",
    "cli/contract.json",
    "rustfmt.toml",
    "binding/build.rs",
    "binding/cargo-config.toml",
    "binding/io-adapter.json",
    "binding/lite.rs",
    "src/main.rs",
    "src/kit.rs",
    "src/support.rs",
    "src/source.rs",
    "src/package.rs",
    "src/paths.rs",
    "tests/it/main.rs",
    "fixtures/PROVENANCE.md",
    "fixtures/SHA256SUMS",
    "fixtures/PCLite-Isolated.ttf",
    "fixtures/blue.psd",
    "fixtures/blue.png",
    "fixtures/red.psd",
    "fixtures/red.png",
    "fixtures/OLD.psd",
    "fixtures/OLD.png",
    "fixtures/NEW.psd",
    "fixtures/NEW.png",
    "fixtures/shadow.psd",
    "fixtures/shadow.png",
    "fixtures/bevel.psd",
    "fixtures/bevel.png",
    "fixtures/adjustments.psd",
    "fixtures/adjustments.png",
];

pub fn kit_dir() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
}

pub fn resource(name: &str) -> PathBuf {
    kit_dir().join(name)
}

/// Replace the named self-referential digest lines with a fixed empty value. `compat.toml`
/// keeps its exact other bytes, including its final LF; `str::lines()` neither adds nor
/// removes a trailing newline.
fn blank_compat_lines(text: &str, keys: &[&str]) -> String {
    text.lines()
        .map(|l| {
            let key = l.split(" = ").next().unwrap_or("");
            if keys.contains(&key) { format!("{key} = \"\"") } else { l.to_string() }
        })
        .collect::<Vec<_>>()
        .join("\n")
        + if text.ends_with('\n') { "\n" } else { "" }
}

/// `kitSha256` over exact file bytes supplied by the caller: one `<sha256>  <path>\n`
/// line per `KIT_FILES` entry, in order, with `compat.toml`'s self-reference blanked.
/// A copied kit read with `-text`/LF attributes must produce the same digest as the
/// committed Git blobs, whatever line endings the local checkout happens to use.
pub fn kit_digest(read_file: impl Fn(&str) -> Result<Vec<u8>, String>) -> Result<String, String> {
    let mut lines = Vec::new();
    for name in KIT_FILES {
        let data = read_file(name)?;
        if *name == "compat.toml" {
            // `kitSha256` cannot hash itself; use the fixed empty placeholder for this one line.
            let text = String::from_utf8(data).map_err(|e| format!("compat.toml is not UTF-8: {e}"))?;
            let blank = blank_compat_lines(&text, &["kitSha256"]);
            lines.push(format!("{}  {}\n", digest(blank.as_bytes()), name));
        } else {
            lines.push(format!("{}  {}\n", digest(&data), name));
        }
    }
    Ok(digest(lines.join("").as_bytes()))
}

/// Verify the kit is complete, its fixture hashes are self-consistent and the exact
/// adapter/binding/licence resources have the bytes the compiled-in recipe expects.
pub fn check_kit(compat: &Value) -> Result<String, String> {
    let kit_sha = kit_digest(|name| read(&resource(name)).map_err(|e| format!("incomplete kit: {e}")))?;
    let expected = compat["kitSha256"].as_str().ok_or("compat.toml lacks kitSha256")?;
    if kit_sha != expected {
        return Err(format!(
            "kit resource mismatch (line endings, missing or changed files): expected {expected}, got {kit_sha}\ncheck packaging/lite/.gitattributes and copy the directory byte-for-byte"
        ));
    }
    // Reject CRLF in the hashed text resources explicitly: a clear Windows autocrlf diagnostic.
    // The CLI entry, launchers and package template must stay LF for both ZIP bytes and POSIX execution.
    for name in [
        "binding/io-adapter.json",
        "binding/lite.rs",
        "compat.toml",
        "tools.toml",
        "src/main.rs",
        "cli/photocraft-lite.mjs",
        "cli/photocraft-lite.cmd",
        "cli/photocraft-lite",
        "cli/package.tpl.json",
        "cli/contract.json",
        "cli-smoke.mjs",
    ] {
        if read(&resource(name))?.windows(2).any(|w| w == b"\r\n") {
            return Err(format!("kit resource {name} has CRLF line endings; copy with `* -text` attributes"));
        }
    }
    Ok(kit_sha)
}

/// Q-01: `recipeSha256` is SHA-256 of compat.toml with both `kitSha256` and `recipeSha256`
/// replaced by `""` (all other bytes, including the final LF, unchanged). It is therefore
/// reproducible from the audited recipe data alone, and independent of the kit's own digest.
pub fn recipe_digest(compat_text: &str) -> String {
    digest(blank_compat_lines(compat_text, &["kitSha256", "recipeSha256"]).as_bytes())
}

/// Q-01: the two `lib.rs` anchor digests are SHA-256 of `binding/io-adapter.json`'s exact
/// `edits[import/export].before` strings — the same bytes whose uniqueness `apply_edits` checks.
pub fn anchor_digests(adapter: &Value) -> Result<(String, String), String> {
    let edits = adapter["edits"].as_array().ok_or("adapter has no edits")?;
    let before = |id: &str| -> Result<String, String> {
        let matches: Vec<&Value> = edits.iter().filter(|e| e["id"] == id).collect();
        if matches.len() != 1 {
            return Err(format!("adapter has no unique {id} edit"));
        }
        Ok(digest(matches[0]["before"].as_str().ok_or("adapter edit lacks before")?.as_bytes()))
    };
    Ok((before("import")?, before("export")?))
}

/// Q-01/Q-04: recompute the declared recipe, resource and anchor digests before any command.
/// `inputsVersion` and `[inputs].version` are documentation of the audited baseline only; the
/// real input version is read from the source and never gated by these values.
fn check_recipe_data(json: &Value, text: &str) -> Result<(), String> {
    let declared = json["recipeSha256"].as_str().ok_or("compat.toml lacks recipeSha256")?;
    if recipe_digest(text) != declared {
        return Err("compat.toml recipeSha256 disagrees with the audited recipe data".into());
    }
    let adapter_bytes = read(&resource("binding/io-adapter.json"))?;
    let expected_adapter = json["adapterSha256"].as_str().ok_or("compat.toml lacks adapterSha256")?;
    if digest(&adapter_bytes) != expected_adapter {
        return Err("io-adapter.json does not match the audited recipe".into());
    }
    let adapter: Value = serde_json::from_slice(&adapter_bytes).map_err(|e| format!("parse adapter: {e}"))?;
    if adapter["id"] != RECIPE_ID {
        return Err("adapter recipe id mismatch".into());
    }
    let (import, export) = anchor_digests(&adapter)?;
    if json["anchorImportSha256"] != import || json["anchorExportSha256"] != export {
        return Err("compat.toml anchor digests disagree with io-adapter.json".into());
    }
    let front = json["inputs"]
        .as_array()
        .ok_or("compat.toml has no inputs")?
        .iter()
        .find_map(|r| r["front"][".cargo/config.toml"].as_str())
        .ok_or("compat.toml lacks the audited Cargo config")?;
    if digest(&read(&resource("binding/cargo-config.toml"))?) != front {
        return Err("binding/cargo-config.toml does not match the audited front image".into());
    }
    for (res, key) in [
        ("binding/build.rs", "buildRsSha256"),
        ("binding/lite.rs", "bindingSha256"),
        ("cli/photocraft-lite.mjs", "cliEntrySha256"),
        ("cli/photocraft-lite.cmd", "cliCmdSha256"),
        ("cli/photocraft-lite", "cliLauncherSha256"),
        ("cli/package.tpl.json", "cliPackageTplSha256"),
        ("cli/contract.json", "cliContractSha256"),
        ("cli-smoke.mjs", "cliSmokeSha256"),
    ] {
        if digest(&read(&resource(res))?) != json[key].as_str().unwrap_or("") {
            return Err(format!("{res} does not match the audited recipe"));
        }
    }
    let baseline = json["inputsVersion"].as_str().ok_or("compat.toml lacks inputsVersion")?;
    for r in json["inputs"].as_array().ok_or("compat.toml has no inputs")? {
        if r["version"] != baseline || r["recipeId"] != RECIPE_ID {
            return Err("compat.toml input baseline version or recipe id is inconsistent".into());
        }
    }
    Ok(())
}

pub fn load_compat() -> Result<Value, String> {
    let text = fs::read_to_string(resource("compat.toml")).map_err(|e| format!("read compat.toml: {e}"))?;
    let v: toml::Value = toml::from_str(&text).map_err(|e| format!("parse compat.toml: {e}"))?;
    let json = serde_json::to_value(v).map_err(|e| format!("compat.toml as JSON: {e}"))?;
    if json["recipeId"] != RECIPE_ID {
        return Err("compat.toml has an unknown recipe id".into());
    }
    check_recipe_data(&json, &text)?;
    Ok(json)
}

/// Version strings recorded in tools.toml, for preflight and the acceptance record.
pub fn tools_spec() -> Result<Value, String> {
    let text = fs::read_to_string(resource("tools.toml")).map_err(|e| format!("read tools.toml: {e}"))?;
    let v: toml::Value = toml::from_str(&text).map_err(|e| format!("parse tools.toml: {e}"))?;
    serde_json::to_value(v).map_err(|e| format!("tools.toml as JSON: {e}"))
}

/// True if the string is exactly `vMAJOR.MINOR.PATCH` (plus optional suffix).
pub fn node_version(text: &str) -> Result<(u64, u64, u64), String> {
    let t = text.trim().trim_start_matches('v');
    let nums: Vec<&str> = t.split('.').collect();
    let major = nums.first().and_then(|s| s.parse::<u64>().ok()).ok_or_else(|| format!("bad node version {text:?}"))?;
    let minor = nums.get(1).and_then(|s| s.parse::<u64>().ok()).unwrap_or(0);
    let patch = nums.get(2).and_then(|s| s.trim_end_matches(|c: char| !c.is_ascii_digit()).parse::<u64>().ok()).unwrap_or(0);
    Ok((major, minor, patch))
}

pub fn git_version(text: &str) -> Result<(u64, u64), String> {
    let t = text.trim().strip_prefix("git version ").unwrap_or(text.trim());
    let nums: Vec<&str> = t.split('.').collect();
    let major = nums.first().and_then(|s| s.parse::<u64>().ok()).ok_or_else(|| format!("bad git version {text:?}"))?;
    let minor = nums.get(1).and_then(|s| s.trim_end_matches(|c: char| !c.is_ascii_digit()).parse::<u64>().ok()).unwrap_or(0);
    Ok((major, minor))
}

/// The compressed-artifact and ZIP contracts, for the record only.
pub fn acceptance_nodes(tools: &Value, sizes: &Value) -> Value {
    json!({
        "automatic": [
            "tool version preflight and kit resource integrity",
            "explicit source identity, clean Git state or audited snapshot",
            "exact six-file private adaptation with before/after images",
            "isolated cargo rustc with --cfg photocraft_lite_entry",
            "wasm-bindgen --target web glue and types generation",
            "wasm-opt -Oz final module",
            "final module ABI: imports, exports, externref table, interface and engine versions",
            "generated glue initSync and async init through Node",
            "seven legal local PSD samples' PNG bytes and decoded RGBA (regression references)",
            "font, text-bounds, visibility, damaged-input, disable and reuse behaviour",
            "CLI smoke: --version, --help, render, text-bounds, fonts, spaces/Unicode paths and negative categories",
            "non-builtin font family registration, isolation and restore",
            "verification summary: non-empty, complete and entirely passing",
            "ZIP hash sidecar, SHA256SUMS, compression round-trip, canonical ZIP re-read"
        ],
        "independent": [
            "same-commit full Web build and its PNG/RGBA comparison through the real consumer's full-Web runtime adapter",
            "real ag-psd consumer at commit 28abc4eda40322866b55efbfd4f17d4e26c61f5e in an isolated test directory",
            "cargo test/clippy/layers/wasm/test-corpus for the crates changed",
            "clean-checkout repeat build on a second platform",
            "publisher identity, release eligibility and any Fork-specific CI provenance"
        ],
        "tools": tools,
        "sizes": sizes
    })
}

pub fn script(name: &str) -> Result<PathBuf, String> {
    let p = resource(name);
    if !p.is_file() {
        return Err(format!("kit script missing: {}", p.display()));
    }
    Ok(p)
}
