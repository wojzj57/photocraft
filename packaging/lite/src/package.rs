//! Deterministic store-only ZIP, package files, machine-readable records and offline re-checks.

use std::collections::{BTreeMap, BTreeSet};
use std::ffi::OsStr;
use std::fs;
use std::path::Path;
use std::process::Command;

use serde_json::{Value, json};

use crate::kit::{OUT_NAME, acceptance_nodes, resource, script};
use crate::source::{Source, cli_files, expected_files, legacy_files};
use crate::support::{digest, json_pretty, read, stdin_output};

/// The root, extensionless POSIX launcher is the only executable ZIP member.
pub const POSIX_LAUNCHER: &str = "photocraft-lite";

const DOS_TIME: u16 = 0;
const DOS_DATE: u16 = 0x0021;

fn crc32(bytes: &[u8]) -> u32 {
    let mut crc = 0xffff_ffffu32;
    for &b in bytes {
        crc ^= u32::from(b);
        for _ in 0..8 {
            crc = if crc & 1 != 0 { (crc >> 1) ^ 0xedb8_8320 } else { crc >> 1 };
        }
    }
    !crc
}

fn u16le(v: u16, out: &mut Vec<u8>) {
    out.extend_from_slice(&v.to_le_bytes());
}
fn u32le(v: u32, out: &mut Vec<u8>) {
    out.extend_from_slice(&v.to_le_bytes());
}

/// Unix external attributes for one member: `0100755` only for the POSIX launcher,
/// `0100644` for every ordinary file. The creator system byte keeps that distinction.
fn unix_mode(name: &str) -> (u8, u32) {
    if name.rsplit('/').next() == Some(POSIX_LAUNCHER) && name.matches('/').count() == 1 { (3, 0o100755 << 16) } else { (3, 0o100644 << 16) }
}

/// Canonical store-only ZIP: fixed order, DOS time, permissions and no extra fields.
pub fn zip_store(files: &BTreeMap<String, Vec<u8>>) -> Result<Vec<u8>, String> {
    zip_store_with_modes(files, None)
}

/// Build canonical bytes with an optional explicit mode override per member. `None` means
/// the standard contract; strict package verification passes the mode actually recorded in
/// the central directory, so a wrong mode cannot be reconstructed as a different package.
pub fn zip_store_with_modes(files: &BTreeMap<String, Vec<u8>>, modes: Option<&BTreeMap<String, (u8, u32)>>) -> Result<Vec<u8>, String> {
    let mut out = Vec::new();
    let mut central: Vec<(String, u32, u32, u32)> = Vec::new();
    for (name, data) in files {
        let name_bytes = name.as_bytes();
        if name_bytes.len() > u16::MAX as usize || data.len() > u32::MAX as usize {
            return Err(format!("ZIP entry too large: {name}"));
        }
        let crc = crc32(data);
        let offset = u32::try_from(out.len()).map_err(|_| "ZIP offset overflow")?;
        u32le(0x0403_4b50, &mut out);
        u16le(20, &mut out);
        u16le(0, &mut out);
        u16le(0, &mut out);
        u16le(DOS_TIME, &mut out);
        u16le(DOS_DATE, &mut out);
        u32le(crc, &mut out);
        u32le(data.len() as u32, &mut out);
        u32le(data.len() as u32, &mut out);
        u16le(name_bytes.len() as u16, &mut out);
        u16le(0, &mut out);
        out.extend_from_slice(name_bytes);
        out.extend_from_slice(data);
        central.push((name.clone(), crc, data.len() as u32, offset));
    }
    let central_start = u32::try_from(out.len()).map_err(|_| "ZIP central start overflow")?;
    for (name, crc, size, offset) in &central {
        let name_bytes = name.as_bytes();
        u32le(0x0201_4b50, &mut out);
        let (made_by, attr) = modes.and_then(|m| m.get(name)).copied().unwrap_or_else(|| unix_mode(name));
        u16le(20 | (u16::from(made_by) << 8), &mut out);
        u16le(20, &mut out);
        u16le(0, &mut out);
        u16le(0, &mut out);
        u16le(DOS_TIME, &mut out);
        u16le(DOS_DATE, &mut out);
        u32le(*crc, &mut out);
        u32le(*size, &mut out);
        u32le(*size, &mut out);
        u16le(name_bytes.len() as u16, &mut out);
        u16le(0, &mut out);
        u16le(0, &mut out);
        u16le(0, &mut out);
        u16le(0, &mut out);
        u32le(attr, &mut out);
        u32le(*offset, &mut out);
        out.extend_from_slice(name_bytes);
    }
    let central_size = u32::try_from(out.len()).map_err(|_| "ZIP central size overflow")? - central_start;
    u32le(0x0605_4b50, &mut out);
    u16le(0, &mut out);
    u16le(0, &mut out);
    u16le(central.len() as u16, &mut out);
    u16le(central.len() as u16, &mut out);
    u32le(central_size, &mut out);
    u32le(central_start, &mut out);
    u16le(0, &mut out);
    Ok(out)
}

/// A canonical ZIP's entries together with each member's central-directory creator/mode.
pub type ZipMembers = (BTreeMap<String, Vec<u8>>, BTreeMap<String, (u8, u32)>);

/// Read canonical ZIP bytes and return both the entries and their central-directory modes.
/// Historical 13-file packages used creator 0 and `0100644`; new packages use Unix creator 3
/// with the launcher at `0100755`. In both cases the recorded modes are used to reconstruct
/// the exact bytes, so neither a changed mode nor a changed creator can be smuggled in.
pub fn unzip_store_modes(zip: &[u8]) -> Result<ZipMembers, String> {
    let u16 = |p: usize| u16::from_le_bytes([zip[p], zip[p + 1]]);
    let u32 = |p: usize| u32::from_le_bytes([zip[p], zip[p + 1], zip[p + 2], zip[p + 3]]);
    let mut entries = BTreeMap::new();
    let mut seen = BTreeSet::new();
    let mut offsets: BTreeMap<String, usize> = BTreeMap::new();
    let mut i = 0usize;
    while i + 4 <= zip.len() && &zip[i..i + 4] == b"PK\x03\x04" {
        if i + 30 > zip.len() {
            return Err("truncated ZIP local header".into());
        }
        if u16(i + 6) != 0 || u16(i + 8) != 0 || u16(i + 10) != DOS_TIME || u16(i + 12) != DOS_DATE {
            return Err("unexpected ZIP flags, method or timestamp".into());
        }
        let crc = u32(i + 14);
        let size = u32(i + 18) as usize;
        if u32(i + 22) != size as u32 {
            return Err("ZIP local sizes disagree".into());
        }
        let name_len = u16(i + 26) as usize;
        let extra_len = u16(i + 28) as usize;
        let start = i + 30 + name_len + extra_len;
        let end = start.checked_add(size).ok_or("ZIP entry size overflow")?;
        if extra_len != 0 || end > zip.len() {
            return Err("unexpected ZIP extra field or truncated entry".into());
        }
        let name = String::from_utf8(zip[i + 30..i + 30 + name_len].to_vec()).map_err(|e| format!("bad ZIP name: {e}"))?;
        if !seen.insert(name.clone()) {
            return Err(format!("duplicate ZIP entry: {name}"));
        }
        let data = zip[start..end].to_vec();
        if crc32(&data) != crc {
            return Err(format!("ZIP CRC mismatch for {name}"));
        }
        entries.insert(name.clone(), data);
        offsets.insert(name, i);
        i = end;
    }
    if entries.is_empty() {
        return Err("ZIP has no entries".into());
    }
    let eocd = zip.len().checked_sub(22).ok_or("truncated ZIP end-of-central-directory record")?;
    if &zip[eocd..eocd + 4] != b"PK\x05\x06" {
        return Err("ZIP has no canonical end-of-central-directory record".into());
    }
    let central_start = u32(eocd + 16) as usize;
    let central_size = u32(eocd + 12) as usize;
    let count = u16(eocd + 10) as usize;
    if u16(eocd + 8) as usize != count || count != entries.len() || central_start != i || central_start.checked_add(central_size) != Some(eocd) {
        return Err("ZIP central directory bounds disagree".into());
    }
    let mut modes = BTreeMap::new();
    let mut p = central_start;
    while p + 46 <= eocd && &zip[p..p + 4] == b"PK\x01\x02" {
        let name_len = u16(p + 28) as usize;
        let extra_len = u16(p + 30) as usize;
        let comment_len = u16(p + 32) as usize;
        if extra_len != 0 || comment_len != 0 || p + 46 + name_len + extra_len + comment_len > eocd {
            return Err("truncated or non-canonical ZIP central header".into());
        }
        let name = String::from_utf8(zip[p + 46..p + 46 + name_len].to_vec()).map_err(|e| format!("bad ZIP central name: {e}"))?;
        let Some(local) = offsets.get(&name).copied() else { return Err("ZIP central entry has no local file".into()) };
        if u16(p + 4) & 0xff != 20
            || u16(p + 6) != 20
            || u16(p + 8) != 0
            || u16(p + 10) != 0
            || u16(p + 12) != DOS_TIME
            || u16(p + 14) != DOS_DATE
            || u16(p + 34) != 0
            || u16(p + 36) != 0
        {
            return Err("ZIP central header is not canonical".into());
        }
        let offset = u32(p + 42) as usize;
        if offset != local
            || u16(p + 6) != 20
            || u32(p + 20) as usize != entries[&name].len()
            || u32(p + 24) as usize != entries[&name].len()
            || u32(p + 16) != crc32(&entries[&name])
        {
            return Err("ZIP central header disagrees with its local file".into());
        }
        let creator = u8::try_from(u16(p + 4) >> 8).map_err(|_| "ZIP creator system out of range")?;
        let attr = u32(p + 38);
        if creator > 3 || attr != (if creator == 0 { 0o100644 << 16 } else { unix_mode(&name).1 }) {
            return Err("ZIP central directory has an unexpected creator or file mode".into());
        }
        modes.insert(name, (creator, attr));
        p += 46 + name_len + extra_len + comment_len;
    }
    if p != eocd || modes.len() != entries.len() {
        return Err("ZIP central directory is incomplete".into());
    }
    if zip_store_with_modes(&entries, Some(&modes))? != zip {
        return Err("ZIP is not the canonical store-only format (central directory, truncation or tail data)".into());
    }
    Ok((entries, modes))
}

fn put(files: &mut BTreeMap<String, Vec<u8>>, dir: &str, name: &str, data: Vec<u8>) {
    files.insert(format!("{dir}/{name}"), data);
}

fn shipped_readme(version: &str, source: &Source) -> String {
    let who = source.commit.clone().unwrap_or_else(|| "an audited local source snapshot".into());
    format!(
        "# PhotoCraft Lite {version}

A single-purpose, headless WebAssembly build of PhotoCraft's real I/O and CPU compositor: import
PSD bytes, export a flat PNG, query text bounds. Interface version 1 (not the product version).
Built from {who} by a portable, independently copied packaging kit. This is a source-build
artifact, not a publisher-signed release.

## Files

- `ag-psd-photocraft_bg.wasm` — the complete, uncompressed WASM module. This is the product
  artifact; pass its raw bytes to a consumer. Do not pass the glue, a ZIP, or a compressed part.
- `ag-psd-photocraft.js`, `ag-psd-photocraft.d.ts`, `ag-psd-photocraft_bg.wasm.d.ts` —
  wasm-bindgen 0.2.130's generated ESM glue and types, for direct Engine v1 users.
- `manifest.json`, `SHA256SUMS` — provenance, tool versions and per-file hashes covering the
  other 16 files. The verification record and the ZIP hash sidecar are external to this ZIP.
- `photocraft-lite.mjs`, `photocraft-lite.cmd`, `photocraft-lite`, `package.json` — the offline
  Node CLI, its Windows wrapper, its POSIX launcher and a private ESM package marker.
- `LICENSE-MIT`, `LICENSE-APACHE`, `NOTICE`, `ATTRIBUTION.md`, `licenses/OFL-*.txt` — the input
  source's code and two bundled OFL fonts' licences.

## CLI

Requirements: Node.js >= 22 on PATH, this directory unpacked with ordinary file permissions.
No npm install, no network, no native binary and no extra files. From any cwd:

```sh
# POSIX (the extensionless launcher is marked executable in the ZIP):
./photocraft-lite --version
./photocraft-lite --help
./photocraft-lite render INPUT.psd -o OUTPUT.png [--font PATH]...
./photocraft-lite text-bounds INPUT.psd [--font PATH]...   # one JSON object on stdout
# Windows:
photocraft-lite.cmd render INPUT.psd -o OUTPUT.png
# Or on any platform, independently of the launcher's executable bit:
node photocraft-lite.mjs render INPUT.psd -o OUTPUT.png
```

`--font` may be repeated and loads extra font bytes only for this invocation. Paths may contain
spaces and non-ASCII characters. `--version` prints the product version from `manifest.json`;
`--help` prints the complete command surface. `render` writes a new PNG and refuses an existing
output or the input path as output; `text-bounds` writes no file. Errors go to stderr with a
fixed category (`usage`, `input`, `font`, `output`, `runtime`, `render`, `text-bounds`,
`internal`), exit nonzero and leave no half-written output. If an unpacker drops the executable
bit, use `node photocraft-lite.mjs` directly.

## Direct ESM use

```js
import init, {{ Engine, interface_version }} from './ag-psd-photocraft.js';
const wasm = await fetch(new URL('./ag-psd-photocraft_bg.wasm', import.meta.url));
await init({{ module_or_path: wasm }});
// or, with the bytes already available: initSync({{ module: bytes }})
const engine = new Engine();
const png = engine.render_png(psdBytes);
const bounds = JSON.parse(engine.text_bounds(psdBytes));
engine.free();
```

`render_png` returns a `Uint8Array` of PNG bytes; `text_bounds` returns JSON with `version`,
`warnings` and a `text` array of `{{name, text, family, bounds}}` in document coordinates.
`register_font(fontBytes)` returns a JSON array of family names; `has_font`, `version` and
`disable` are available. Memory belongs to the module: discard the instance after a trap and
call `disable()` on handles that must not be reused.

## Limits

PSD bytes only (the name is fixed internally), flat PNG export only, CPU compositor, no GUI,
automation interface, panels or command registry. The stored merged composite is never used in
place of a layer-tree redraw. This is not a general-purpose image converter.

## Verification boundary

The portable packaging kit's `--verify-only` re-checks an existing package offline: the external
sidecar, canonical ZIP bytes and entry whitelist, `SHA256SUMS`, manifest and the final module's
ABI through Node. It does not replay the seven fixtures, prove the publisher's identity or
confirm a same-commit full-Web comparison. With `--source` and `--require-report` it additionally
checks the recorded source identity, adaptation recipe and a successful verification record.
"
    )
}

/// The exact CLI bytes shipped by this kit: audited resources, version substituted into the
/// private package template only. Strict verification compares these same trusted bytes, so
/// rewriting `SHA256SUMS`, the sidecar and the report together cannot bless a changed CLI.
pub fn cli_bytes(version: &str) -> Result<BTreeMap<String, Vec<u8>>, String> {
    let template = String::from_utf8(read(&resource("cli/package.tpl.json"))?).map_err(|e| format!("CLI package template is not UTF-8: {e}"))?;
    let marker = template.match_indices("{{VERSION}}").collect::<Vec<_>>();
    if marker.len() != 1 {
        return Err("CLI package template has no unique version marker".into());
    }
    let marker_value: Value =
        serde_json::from_str(template.replace("{{VERSION}}", "0.0.0").as_str()).map_err(|e| format!("CLI package template is not JSON: {e}"))?;
    if marker_value["private"] != true
        || marker_value["type"] != "module"
        || marker_value["name"] != "photocraft-lite"
        || marker_value["engines"]["node"] != ">=22"
    {
        return Err("CLI package template has the wrong private ESM contract".into());
    }
    let mut out = BTreeMap::new();
    for name in cli_files() {
        let data = if name == "package.json" {
            template.replace("{{VERSION}}", version).into_bytes()
        } else {
            read(&resource(&format!("cli/{name}"))).map_err(|e| format!("incomplete CLI kit resource: {e}"))?
        };
        out.insert(name, data);
    }
    Ok(out)
}

/// The 17 package files: the original 13 plus the four audited CLI resources.
pub fn package_files(stage: &Path, copy: &Path, source: &Source, tools: &Value, kit_sha: &str, recipe_sha: &str) -> Result<BTreeMap<String, Vec<u8>>, String> {
    let dir = format!("photocraft-lite-{}", source.version);
    let mut files = BTreeMap::new();
    for name in ["ag-psd-photocraft_bg.wasm", "ag-psd-photocraft.js", "ag-psd-photocraft.d.ts", "ag-psd-photocraft_bg.wasm.d.ts"] {
        put(&mut files, &dir, name, read(&stage.join(name))?);
    }
    for (from, to) in [
        ("LICENSE-MIT", "LICENSE-MIT"),
        ("LICENSE-APACHE", "LICENSE-APACHE"),
        ("NOTICE", "NOTICE"),
        ("ATTRIBUTION.md", "ATTRIBUTION.md"),
        ("assets/fonts/OFL-Inter.txt", "licenses/OFL-Inter.txt"),
        ("assets/fonts/OFL-JetBrainsMono.txt", "licenses/OFL-JetBrainsMono.txt"),
    ] {
        put(&mut files, &dir, to, read(&copy.join(from))?);
    }
    put(&mut files, &dir, "README.md", shipped_readme(&source.version, source).into_bytes());
    for (name, data) in cli_bytes(&source.version)? {
        put(&mut files, &dir, &name, data);
    }
    let manifest = json!({
        "schema": 1,
        "product": "photocraft-lite",
        "version": source.version,
        "interface": 1,
        "target": "wasm32-unknown-unknown",
        "limits": { "import": "PSD bytes only", "export": "flat PNG only", "renderer": "CPU", "gui": false },
        "cli": {
            "schema": 1,
            "version": source.version,
            "entry": "photocraft-lite.mjs",
            "requires": { "node": ">=22" },
            "commands": ["render", "text-bounds"]
        },
        "source": source.json(),
        "packager": source.packager(kit_sha, recipe_sha),
        "tools": tools,
    });
    put(&mut files, &dir, "manifest.json", json_pretty(&manifest)?);
    let mut sums = String::new();
    for (name, data) in &files {
        sums.push_str(&format!("{}  {}\n", digest(data), name.strip_prefix(&format!("{dir}/")).unwrap_or(name)));
    }
    put(&mut files, &dir, "SHA256SUMS", sums.into_bytes());
    let actual: BTreeSet<String> = files.keys().map(|k| k.strip_prefix(&format!("{dir}/")).unwrap_or(k).to_string()).collect();
    if actual != expected_files() {
        return Err("package file set differs from the audited 17-file contract".into());
    }
    Ok(files)
}

/// The external verification record, written only after a passing, non-empty acceptance set.
pub struct RecordParts<'a> {
    pub source: &'a Source,
    pub kit_sha: &'a str,
    pub recipe_sha: &'a str,
    pub zip_info: &'a Value,
    pub sizes: &'a Value,
    pub cargo_wasm: &'a [u8],
    pub glue_wasm: &'a [u8],
    pub final_wasm: &'a [u8],
    pub abi: &'a Value,
    pub verification: &'a Value,
    pub cli_acceptance: &'a Value,
    pub tools: &'a Value,
}

pub fn record(p: &RecordParts<'_>) -> Result<Value, String> {
    let (source, kit_sha, recipe_sha, zip_info, sizes) = (p.source, p.kit_sha, p.recipe_sha, p.zip_info, p.sizes);
    let (cargo_wasm, glue_wasm, final_wasm, abi, verification, cli_acceptance, tools) =
        (p.cargo_wasm, p.glue_wasm, p.final_wasm, p.abi, p.verification, p.cli_acceptance, p.tools);
    assert_verification(verification, final_wasm, abi)?;
    assert_cli_acceptance(cli_acceptance, final_wasm, &source.version)?;
    let acceptance = acceptance_nodes(tools, sizes);
    Ok(json!({
        "schema": 1,
        "version": source.version,
        "head": source.commit,
        "tree": source.tree,
        "zip": zip_info,
        "cargoWasm": { "bytes": cargo_wasm.len(), "sha256": digest(cargo_wasm) },
        "glueWasm": { "bytes": glue_wasm.len(), "sha256": digest(glue_wasm) },
        "finalWasm": { "bytes": final_wasm.len(), "sha256": digest(final_wasm) },
        "sizes": sizes,
        "abi": abi,
        "source": source.json(),
        "packager": source.packager(kit_sha, recipe_sha),
        "acceptance": acceptance,
        "verification": verification,
        "cliAcceptance": cli_acceptance.clone(),
    }))
}

/// A CLI smoke result is real evidence only when it is complete, all passing and bound to
/// this build's WASM, version and the kit's own trusted CLI bytes. The 49 WASM checks keep
/// their own separate `verification` contract; neither may go green for the other.
pub fn assert_cli_acceptance(v: &Value, wasm: &[u8], version: &str) -> Result<(), String> {
    let err = |s: &str| Err(format!("CLI acceptance {s}"));
    if v["schema"] != 1 || v["version"] != version {
        return err("has the wrong schema or product version");
    }
    if v["wasmSha256"] != digest(wasm) {
        return err("WASM digest disagrees with this package's final module");
    }
    let trusted = cli_bytes(version)?;
    for (key, name) in [
        ("entrySha256", "photocraft-lite.mjs"),
        ("cmdSha256", "photocraft-lite.cmd"),
        ("launcherSha256", "photocraft-lite"),
        ("packageJsonSha256", "package.json"),
    ] {
        if v[key] != digest(&trusted[name]) {
            return err("CLI resource digest disagrees with the audited kit bytes");
        }
    }
    let summary = &v["summary"];
    let checks = v["checks"].as_array().ok_or("CLI acceptance produced no checks array")?;
    let total = summary["total"].as_u64().ok_or("CLI acceptance.summary.total missing")?;
    let passed = summary["passed"].as_u64().ok_or("CLI acceptance.summary.passed missing")?;
    let failed = summary["failed"].as_u64().ok_or("CLI acceptance.summary.failed missing")?;
    if total == 0 || total != checks.len() as u64 || total != passed || failed != 0 {
        return err("summary is not a complete pass");
    }
    if !v["errors"].as_array().is_some_and(|a| a.is_empty()) {
        return err("errors is not empty");
    }
    if checks.iter().any(|c| c["pass"] != true) {
        return err("has a failed check");
    }
    if !v["cases"].as_array().is_some_and(|a| !a.is_empty()) {
        return err("has no negative-case record");
    }
    // One shared, cross-platform expectation list: a report that drops a case and shrinks
    // its counters, repeats one case in place of another, or forges a successful negative
    // cannot pass by being self-consistent.
    let contract: Value = serde_json::from_slice(&read(&resource("cli/contract.json"))?).map_err(|e| format!("CLI contract is not JSON: {e}"))?;
    if contract["schema"] != 1 {
        return err("contract has an unknown schema");
    }
    let expected = contract["checks"].as_array().ok_or("CLI contract lacks checks")?;
    let names: Vec<&str> = checks.iter().filter_map(|c| c["name"].as_str()).collect();
    let unique: BTreeSet<&str> = names.iter().copied().collect();
    if unique.len() != names.len() || names.len() != expected.len() {
        return err("check names are duplicated or incomplete");
    }
    for e in expected {
        let name = e.as_str().ok_or("CLI contract has a bad check name")?;
        if !unique.contains(name) {
            return err("check names disagree with the audited contract");
        }
    }
    let cases = v["cases"].as_array().ok_or("CLI acceptance has no cases array")?;
    let negatives = contract["negatives"].as_array().ok_or("CLI contract lacks negatives")?;
    let labels: BTreeSet<&str> = cases.iter().filter_map(|c| c["label"].as_str()).collect();
    if labels.len() != cases.len() || cases.len() != negatives.len() {
        return err("negative cases are duplicated or incomplete");
    }
    for n in negatives {
        let label = n["label"].as_str().ok_or("CLI contract has a bad negative label")?;
        let category = n["category"].as_str().ok_or("CLI contract has a bad negative category")?;
        if !labels.contains(label) {
            return err("negative labels disagree with the audited contract");
        }
        let found: Vec<&Value> = cases.iter().filter(|c| c["label"] == label).collect();
        if found.len() != 1 || found[0]["exit"].as_i64().is_none_or(|x| x == 0) || found[0]["category"].as_str() != Some(category) {
            return err("a negative case lacks a nonzero exit or its expected category");
        }
    }
    Ok(())
}

/// F-01: the success condition is code, not a README convention.
pub fn assert_verification(v: &Value, final_wasm: &[u8], abi: &Value) -> Result<(), String> {
    let summary = &v["summary"];
    let checks = v["checks"].as_array().ok_or("verification host produced no checks array")?;
    let total = summary["total"].as_u64().ok_or("verification.summary.total missing")?;
    let passed = summary["passed"].as_u64().ok_or("verification.summary.passed missing")?;
    let failed = summary["failed"].as_u64().ok_or("verification.summary.failed missing")?;
    if total == 0 || total != checks.len() as u64 || total != passed || failed != 0 {
        return Err(format!("verification summary is not a complete pass: total={total}, passed={passed}, failed={failed}, checks={}", checks.len()));
    }
    if !v["errors"].as_array().is_some_and(|a| a.is_empty()) {
        return Err("verification.errors is not empty".into());
    }
    if checks.iter().any(|c| c["pass"] != true) {
        return Err("a verification check did not pass".into());
    }
    if v["artifacts"]["wasm"]["sha256"] != digest(final_wasm) {
        return Err("verification artifacts.wasm.sha256 does not match this build's final module".into());
    }
    if v["abi"]["hasLiteMarker"] != true || abi["interfaceVersion"] != 1 || abi["engineVersion"] != 1 {
        return Err("verification ABI / interface / Engine version mismatch".into());
    }
    if abi["arities"]["engine_render_png"] != 3 || abi["externrefTableLength"] != 1028 {
        return Err("ABI arities or externref table differ from Engine v1".into());
    }
    Ok(())
}

/// Strict offline re-check of a ZIP + sidecar, optionally with source/report binding.
pub fn verify_only(zip_path: &Path, source_arg: Option<&Path>, require_report: bool, compat: &Value) -> Result<Value, String> {
    let zip = read(zip_path)?;
    let sidecar = zip_path.with_extension("zip.sha256");
    let expected = fs::read_to_string(&sidecar).map_err(|e| format!("read {}: {e}", sidecar.display()))?;
    let hash = digest(&zip);
    let name = zip_path.file_name().and_then(OsStr::to_str).unwrap_or("");
    if expected.trim() != format!("{hash}  {name}") {
        return Err(format!("ZIP sidecar mismatch: expected {hash}  {name}, got {:?}", expected.trim()));
    }
    let version = name.strip_prefix("photocraft-lite-").and_then(|s| s.strip_suffix(".zip")).ok_or("--verify-only needs photocraft-lite-<version>.zip")?;
    if version.is_empty() || version.contains('/') || version.contains('\\') {
        return Err("ZIP name has no valid version".into());
    }
    let prefix = format!("photocraft-lite-{version}/");
    let strict = require_report || source_arg.is_some();
    let (entries, modes) = unzip_store_modes(&zip)?;
    let mut rels = BTreeSet::new();
    for k in entries.keys() {
        if !k.starts_with(&prefix) || k.contains('\\') || k.contains("..") || k.starts_with('/') || k.split('/').any(|c| c.is_empty() || c == "." || c == "..")
        {
            return Err(format!("unsafe or out-of-root ZIP path: {k}"));
        }
        rels.insert(k.strip_prefix(&prefix).unwrap_or(k).to_string());
    }
    // A bare re-check stays able to audit historical 13-file packages. Strict CI mode
    // binds the report/source and therefore requires the complete 17-file CLI contract.
    let exp = if strict { expected_files() } else { legacy_files().union(&cli_files()).cloned().collect() };
    let historical = legacy_files();
    let ok_files = if strict { rels == expected_files() } else { rels == legacy_files() || rels == expected_files() };
    if !ok_files {
        let missing: Vec<_> = exp.difference(&rels).collect();
        let extra: Vec<_> = rels.difference(&historical).collect();
        return Err(format!(
            "ZIP entry whitelist mismatch: expected={}, missing={missing:?}, extra={extra:?}",
            if strict { "17 files" } else { "13 historical or 17 files" }
        ));
    }
    if strict {
        for (name, mode) in &modes {
            if *mode != unix_mode(name) {
                return Err(format!("ZIP central directory has a non-contract mode for {name}"));
            }
        }
    }
    let sums_text = String::from_utf8(entries.get(&format!("{prefix}SHA256SUMS")).ok_or("ZIP lacks SHA256SUMS")?.clone())
        .map_err(|e| format!("SHA256SUMS is not UTF-8: {e}"))?;
    let mut sums: BTreeMap<String, String> = BTreeMap::new();
    for line in sums_text.lines() {
        let (h, f) = line.split_once("  ").ok_or("bad SHA256SUMS line")?;
        if h.len() != 64 || !h.bytes().all(|b| b.is_ascii_hexdigit()) || sums.insert(f.to_string(), h.to_string()).is_some() {
            return Err("bad or duplicate SHA256SUMS line".into());
        }
    }
    for (f, h) in &sums {
        let data = entries.get(&format!("{prefix}{f}")).ok_or_else(|| format!("SHA256SUMS names a missing file: {f}"))?;
        if digest(data) != *h {
            return Err(format!("SHA256SUMS mismatch for {f}"));
        }
    }
    for f in &rels {
        if *f != "SHA256SUMS" && !sums.contains_key(f) {
            return Err(format!("ZIP file not covered by SHA256SUMS: {f}"));
        }
    }
    if strict {
        // The ZIP's own CLI bytes must equal the audited kit resources. This check is
        // independent of SHA256SUMS, the ZIP sidecar and verification.json: rewriting all
        // three digest layers together still cannot bless a changed CLI.
        for (name, data) in cli_bytes(version)? {
            if entries.get(&format!("{prefix}{name}")) != Some(&data) {
                return Err(format!("CLI file {name} disagrees with the audited kit bytes"));
            }
        }
    }
    let wasm = entries.get(&format!("{prefix}{OUT_NAME}_bg.wasm")).ok_or("ZIP lacks the final WASM")?;
    let manifest: Value = serde_json::from_slice(entries.get(&format!("{prefix}manifest.json")).ok_or("ZIP lacks manifest.json")?)
        .map_err(|e| format!("bad manifest.json: {e}"))?;
    if manifest["schema"] != 1 || manifest["interface"] != 1 || manifest["version"] != version || manifest["product"] != "photocraft-lite" {
        return Err("manifest.json has the wrong schema, interface, version or product".into());
    }
    if strict {
        let cli = &manifest["cli"];
        if cli["schema"] != 1
            || cli["version"] != version
            || cli["entry"] != "photocraft-lite.mjs"
            || cli["requires"]["node"] != ">=22"
            || cli["commands"] != json!(["render", "text-bounds"])
        {
            return Err("manifest.json CLI block has the wrong contract".into());
        }
    }
    if manifest["source"]["recipeId"] != compat["recipeId"] || manifest["packager"]["recipeId"] != compat["recipeId"] {
        return Err("manifest.json recipe does not match this kit".into());
    }
    // A Git package records both commit and tree; a snapshot records neither.
    if manifest["source"]["commit"].is_null() != manifest["source"]["tree"].is_null() {
        return Err("manifest source has only one of commit/tree".into());
    }
    if digest(wasm) != *sums.get(&format!("{OUT_NAME}_bg.wasm")).ok_or("SHA256SUMS does not cover the final WASM")? {
        return Err("final WASM does not match SHA256SUMS".into());
    }
    let abi_out = stdin_output(Command::new("node").arg(script("abi.mjs")?).arg("--stdin"), wasm, "node abi.mjs --stdin")?;
    let abi: Value = serde_json::from_slice(&abi_out).map_err(|e| format!("ABI host returned invalid JSON: {e}"))?;
    let mut out = json!({
        "ok": true,
        "zip": { "bytes": zip.len(), "sha256": hash, "name": name },
        "version": version,
        "manifest": { "source": manifest["source"].clone(), "packager": manifest["packager"].clone() },
        "abi": abi,
        "scope": if require_report || source_arg.is_some() { "package integrity, ABI, report and source binding" } else { "package integrity and ABI only" },
    });

    // Optional CI mode: bind the package to the original source and a successful report.
    let report_path = zip_path.parent().unwrap_or(Path::new(".")).join("verification.json");
    let report = if require_report || source_arg.is_some() {
        Some(fs::read(&report_path).map_err(|_| "verification.json could not be read".to_string())?)
    } else {
        None
    };
    let report_value = report.as_ref().map(|b| serde_json::from_slice::<Value>(b).map_err(|e| format!("bad verification.json: {e}"))).transpose()?;
    // Q-03: --source reads verification.json, so it must be strictly checked. A bare
    // --verify-only remains an independent integrity/ABI check and reads no external report.
    if require_report || source_arg.is_some() {
        let v = report_value.as_ref().ok_or("--source/--require-report need verification.json")?;
        check_report(&ReportParts { manifest: &manifest, zip_hash: &hash, zip_bytes: zip.len(), version, compat, wasm, abi: &abi }, v)?;
        out["report"] = json!({ "ok": true, "name": "verification.json" });
    }
    if let (Some(s), Some(v)) = (source_arg, report_value.as_ref()) {
        let bound = bind_source(s, &manifest, v, compat)?;
        out["sourceBinding"] = bound;
    }
    Ok(out)
}

pub struct ReportParts<'a> {
    pub manifest: &'a Value,
    pub zip_hash: &'a str,
    pub zip_bytes: usize,
    pub version: &'a str,
    pub compat: &'a Value,
    pub wasm: &'a [u8],
    pub abi: &'a Value,
}

/// Q-02: bind the report to the actual WASM bytes from the ZIP and to the ABI measured from
/// those same bytes. No empty-byte call and no swallowing a hash-mismatch error.
pub fn check_report(p: &ReportParts<'_>, v: &Value) -> Result<(), String> {
    let (manifest, wasm, abi) = (p.manifest, p.wasm, p.abi);
    let verification = &v["verification"];
    assert_verification(verification, wasm, abi)?;
    // Strict mode also re-checks the complete CLI acceptance record against the same
    // trusted kit bytes, contract and package WASM used at build time.
    assert_cli_acceptance(&v["cliAcceptance"], wasm, p.version)?;
    let wasm_hash = digest(wasm);
    let a = verification["artifacts"]["wasm"]["sha256"].as_str().ok_or("report lacks artifacts.wasm.sha256")?;
    if a != wasm_hash || v["finalWasm"]["sha256"] != wasm_hash {
        return Err("report artifacts/finalWasm hashes disagree with the package WASM".into());
    }
    if v["finalWasm"]["bytes"] != wasm.len() || v["verification"]["artifacts"]["wasm"]["bytes"] != wasm.len() {
        return Err("report WASM byte length disagrees with the package WASM".into());
    }
    // The report's ABI must describe this package, not merely any Engine v1 module.
    if v["abi"] != *abi {
        return Err("report ABI disagrees with the ABI measured from the package WASM".into());
    }
    if v["zip"]["sha256"] != p.zip_hash || v["zip"]["bytes"] != p.zip_bytes {
        return Err("report ZIP hash/bytes disagree with the package".into());
    }
    if v["version"] != p.version || v["head"] != manifest["source"]["commit"] || v["tree"] != manifest["source"]["tree"] {
        return Err("report version/head/tree disagree with manifest".into());
    }
    for k in ["source", "packager"] {
        if v[k] != manifest[k] {
            return Err(format!("report {k} disagrees with manifest"));
        }
    }
    if v["packager"]["kitSha256"] != p.compat["kitSha256"]
        || v["packager"]["recipeId"] != p.compat["recipeId"]
        || v["packager"]["recipeSha256"] != p.compat["recipeSha256"]
    {
        return Err("report kit/recipe disagrees with this kit".into());
    }
    if v["abi"]["interfaceVersion"] != 1 || v["abi"]["engineVersion"] != 1 {
        return Err("report ABI versions disagree".into());
    }
    Ok(())
}

fn bind_source(source: &Path, manifest: &Value, v: &Value, compat: &Value) -> Result<Value, String> {
    crate::support::plain_dir(source)?;
    let source = crate::support::absolute(source)?;
    let ms = &manifest["source"];
    let rs = &v["source"];
    // Git packages record a HEAD-tree blob digest. Recompute it with the same algorithm
    // on --source: never enumerate .git internals, ignored/untracked files or a CRLF
    // worktree. The Git command itself rejects a dirty tree before and after the read.
    let is_git = source.join(".git").exists();
    let (content, items, version, lock) = if is_git {
        let (head, tree, content, items) = crate::source::git_tree_digest_items(&source)?;
        if ms["kind"] != "git" || rs["kind"] != "git" || ms["commit"] != head || ms["tree"] != tree {
            return Err("package/report is not a Git package for this commit/tree".into());
        }
        let get = |p: &str| -> Result<Vec<u8>, String> {
            items.iter().find(|(r, _, _)| r == p).map(|(_, d, _)| d.clone()).ok_or_else(|| format!("HEAD tree lacks {p}"))
        };
        let version = crate::source::toml_version_bytes(&get("Cargo.toml")?)?;
        let lock = digest(&get("Cargo.lock")?);
        (content, items, version, lock)
    } else {
        if ms["kind"] != "snapshot" || rs["kind"] != "snapshot" || !ms["commit"].is_null() || !ms["tree"].is_null() {
            return Err("package/report is not a snapshot package".into());
        }
        let (_, _, content, items) = crate::support::content_sha(&source)?;
        let version = crate::source::toml_version(&source)?;
        let lock = digest(&read(&source.join("Cargo.lock"))?);
        (content, items, version, lock)
    };
    let (six, _) = crate::source::six_sha(&items, &version)?;
    let _ = crate::source::recipe(compat, &six, &content, &lock)?;
    if ms["contentSha256"] != content || rs["contentSha256"] != content || ms["lockSha256"] != lock || rs["lockSha256"] != lock {
        return Err("package/report content or lock digest does not match --source".into());
    }
    if ms["kind"] != rs["kind"] || ms["commit"] != rs["commit"] || ms["tree"] != rs["tree"] {
        return Err("package/report source kind, commit or tree disagree".into());
    }
    if ms["recipeId"] != compat["recipeId"] || rs["recipeId"] != compat["recipeId"] {
        return Err("source recipe disagrees with this kit".into());
    }
    Ok(
        json!({ "ok": true, "kind": ms["kind"], "commit": ms["commit"], "tree": ms["tree"], "contentSha256": content, "lockSha256": lock, "recipeId": compat["recipeId"] }),
    )
}
