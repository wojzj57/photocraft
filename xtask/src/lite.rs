//! `cargo xtask lite`: build, package and verify the PhotoCraft Lite WASM product in one command.
//!
//! Pure Rust (std + serde_json + the workspace's own `sha256` helper). External tools are only
//! the fixed toolchain list in `packaging/lite/README.md`: cargo/rustc 1.100.0 with
//! wasm32-unknown-unknown, wasm-bindgen-cli 0.2.130, wasm-opt (Binaryen 123), and Node for the
//! offline verification host. No bash, no preview, no old artifact, no external local path,
//! no Photoshop, no publishing.

use std::collections::BTreeMap;
use std::ffi::OsStr;
use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

use serde_json::{Value, json};
use xtask::sha256;

use crate::root;

/// Tool versions this entry is fixed to. A missing/mismatched tool fails with an install hint.
const RUST_VERSION: &str = "1.100.0";
const WASM_BINDGEN_VERSION: &str = "0.2.130";
const WASM_OPT_VERSION: &str = "version 123";
const OUT_NAME: &str = "ag-psd-photocraft";

/// Fixed DOS date/time for a store-only ZIP: 1980-01-01 00:00:00, always.
const DOS_TIME: u16 = 0;
const DOS_DATE: u16 = 0x0021;

struct Tool {
    name: &'static str,
    path: PathBuf,
    version: String,
}

fn tool(name: &'static str, version_arg: &[&str], expected: &str, hint: &str) -> Result<Tool, String> {
    let out = Command::new(name).args(version_arg).output().map_err(|e| format!("{name} is required but could not run: {e}\ninstall: {hint}"))?;
    let text = format!("{}{}", String::from_utf8_lossy(&out.stdout), String::from_utf8_lossy(&out.stderr));
    if !out.status.success() || !text.contains(expected) {
        return Err(format!("{name} version mismatch: expected {expected:?}, got {:?}\ninstall: {hint}", text.trim()));
    }
    let path = which(name).ok_or_else(|| format!("{name} not found on PATH\ninstall: {hint}"))?;
    Ok(Tool { name, path, version: text.trim().lines().next().unwrap_or("").to_string() })
}

fn which(name: &str) -> Option<PathBuf> {
    let path = std::env::var_os("PATH")?;
    for dir in std::env::split_paths(&path) {
        let candidate = dir.join(name);
        if candidate.is_file() {
            return Some(candidate);
        }
        if cfg!(windows) {
            for ext in ["exe", "cmd", "bat"] {
                let c = dir.join(format!("{name}.{ext}"));
                if c.is_file() {
                    return Some(c);
                }
            }
        }
    }
    None
}

fn exec(cmd: &mut Command, what: &str) -> Result<(), String> {
    eprintln!("$ {what}");
    let status = cmd.status().map_err(|e| format!("{what}: failed to spawn: {e}"))?;
    if status.success() { Ok(()) } else { Err(format!("{what}: exited with {status}")) }
}

fn output(cmd: &mut Command, what: &str) -> Result<Vec<u8>, String> {
    eprintln!("$ {what}");
    let out = cmd.output().map_err(|e| format!("{what}: failed to spawn: {e}"))?;
    if out.status.success() { Ok(out.stdout) } else { Err(format!("{what}: exited with {}\n{}", out.status, String::from_utf8_lossy(&out.stderr))) }
}

fn digest(bytes: &[u8]) -> String {
    sha256::hex(bytes)
}

fn read(path: &Path) -> Result<Vec<u8>, String> {
    fs::read(path).map_err(|e| format!("read {}: {e}", path.display()))
}

/// `[workspace.package] version`, exactly where `cargo xtask version` and packaging/env.sh read it.
fn workspace_version() -> Result<String, String> {
    let text = fs::read_to_string(root().join("Cargo.toml")).map_err(|e| format!("read Cargo.toml: {e}"))?;
    let mut in_pkg = false;
    for line in text.lines() {
        if line.starts_with('[') {
            in_pkg = line.trim() == "[workspace.package]";
        } else if in_pkg
            && let Some((key, value)) = line.split_once('=')
            && key.trim() == "version"
        {
            let v = value.trim().trim_matches('"').to_string();
            if !v.is_empty() {
                return Ok(v);
            }
        }
    }
    Err("could not read [workspace.package] version from Cargo.toml".into())
}

fn git(args: &[&str]) -> Result<String, String> {
    let out = Command::new("git").current_dir(root()).args(args).output().map_err(|e| format!("git: {e}"))?;
    if !out.status.success() {
        return Err(format!("git {} failed", args.join(" ")));
    }
    Ok(String::from_utf8_lossy(&out.stdout).trim().to_string())
}

/// Refuse the environment overrides that packaging/env.sh would otherwise let a release supply.
fn clean_environment() -> Result<(), String> {
    for var in ["PHOTOCRAFT_VERSION", "PHOTOCRAFT_BUILD_SHA", "PHOTOCRAFT_BUILD_DATE", "RUSTFLAGS"] {
        if std::env::var_os(var).is_some() {
            return Err(format!("{var} must not be set: the Lite product takes its version and build identity from this checkout"));
        }
    }
    let status = git(&["status", "--porcelain"])?;
    // The command itself writes into dist/lite (gitignored), so an untracked dist is fine.
    if status.lines().any(|l| !l.starts_with("?? dist/")) {
        return Err(format!("working tree is not clean:\n{status}"));
    }
    Ok(())
}

/// Parse `cargo rustc --message-format=json` and return this invocation's own cdylib artifact.
fn compiler_artifact(log: &[u8], crate_name: &str) -> Result<PathBuf, String> {
    let mut found = None;
    for line in String::from_utf8_lossy(log).lines() {
        let Ok(v) = serde_json::from_str::<Value>(line) else { continue };
        if v["reason"] != "compiler-artifact" || v["target"]["name"] != crate_name {
            continue;
        }
        let empty: Vec<Value> = Vec::new();
        for f in v["filenames"].as_array().unwrap_or(&empty) {
            if let Some(s) = f.as_str()
                && s.ends_with(".wasm")
            {
                if found.is_some() {
                    return Err("more than one .wasm compiler-artifact for the Lite crate".into());
                }
                found = Some(PathBuf::from(s));
            }
        }
    }
    found.ok_or_else(|| "cargo rustc emitted no .wasm compiler-artifact for the Lite crate".into())
}

/// CRC-32 (IEEE 802.3), for store-only ZIP entries; computed in Rust, no new dependency.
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

/// A deterministic, store-only ZIP. Fixed order, fixed timestamps, fixed permissions, no extra
/// fields and no data descriptor: the same input files always produce the same bytes.
fn zip_store(files: &BTreeMap<String, Vec<u8>>) -> Vec<u8> {
    let mut out = Vec::new();
    let mut central: Vec<(String, u32, u32, u32, u32)> = Vec::new();
    for (name, data) in files {
        let name_bytes = name.as_bytes();
        let crc = crc32(data);
        let offset = out.len() as u32;
        u32le(0x0403_4b50, &mut out);
        u16le(20, &mut out); // version needed
        u16le(0, &mut out); // flags
        u16le(0, &mut out); // stored
        u16le(DOS_TIME, &mut out);
        u16le(DOS_DATE, &mut out);
        u32le(crc, &mut out);
        u32le(data.len() as u32, &mut out);
        u32le(data.len() as u32, &mut out);
        u16le(name_bytes.len() as u16, &mut out);
        u16le(0, &mut out);
        out.extend_from_slice(name_bytes);
        out.extend_from_slice(data);
        central.push((name.clone(), crc, data.len() as u32, offset, 0o100644 << 16));
    }
    let central_start = out.len() as u32;
    for (name, crc, size, offset, external) in &central {
        let name_bytes = name.as_bytes();
        u32le(0x0201_4b50, &mut out);
        u16le(20, &mut out); // version made by (MS-DOS)
        u16le(20, &mut out); // version needed
        u16le(0, &mut out);
        u16le(0, &mut out);
        u16le(DOS_TIME, &mut out);
        u16le(DOS_DATE, &mut out);
        u32le(*crc, &mut out);
        u32le(*size, &mut out);
        u32le(*size, &mut out);
        u16le(name_bytes.len() as u16, &mut out);
        u16le(0, &mut out); // extra
        u16le(0, &mut out); // comment
        u16le(0, &mut out); // disk
        u16le(0, &mut out); // internal attrs
        u32le(*external, &mut out);
        u32le(*offset, &mut out);
        out.extend_from_slice(name_bytes);
    }
    let central_size = out.len() as u32 - central_start;
    u32le(0x0605_4b50, &mut out);
    u16le(0, &mut out);
    u16le(0, &mut out);
    u16le(central.len() as u16, &mut out);
    u16le(central.len() as u16, &mut out);
    u32le(central_size, &mut out);
    u32le(central_start, &mut out);
    u16le(0, &mut out);
    out
}

/// The package's files, all from this checkout or generated by this invocation.
fn package_files(stage: &Path, version: &str, head: &str, tree: &str, tools: &Value) -> Result<BTreeMap<String, Vec<u8>>, String> {
    let root = root();
    let dir = format!("photocraft-lite-{version}");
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
        put(&mut files, &dir, to, read(&root.join(from))?);
    }
    let readme = readme(version, head, tree);
    put(&mut files, &dir, "README.md", readme.into_bytes());
    let manifest = json!({
        "schema": 1,
        "product": "photocraft-lite",
        "version": version,
        "interface": 1,
        "target": "wasm32-unknown-unknown",
        "limits": { "import": "PSD bytes only", "export": "flat PNG only", "renderer": "CPU", "gui": false },
        "source": { "commit": head, "tree": tree, "workspace": "Cargo.toml [workspace.package]" },
        "tools": tools,
    });
    put(&mut files, &dir, "manifest.json", format!("{}\n", serde_json::to_string_pretty(&manifest).map_err(|e| e.to_string())?).into_bytes());
    // SHA256SUMS covers every regular file except itself.
    let mut sums = String::new();
    for (name, data) in &files {
        sums.push_str(&format!("{}  {}\n", digest(data), name.strip_prefix(&format!("{dir}/")).unwrap_or(name)));
    }
    put(&mut files, &dir, "SHA256SUMS", sums.into_bytes());
    Ok(files)
}

fn put(files: &mut BTreeMap<String, Vec<u8>>, dir: &str, name: &str, data: Vec<u8>) {
    files.insert(format!("{dir}/{name}"), data);
}

fn readme(version: &str, head: &str, tree: &str) -> String {
    format!(
        "# PhotoCraft Lite {version}

A single-purpose, headless WebAssembly build of PhotoCraft's real I/O and CPU compositor: import
PSD bytes, export a flat PNG, query text bounds. Interface version 1 (not the product version).
Built from commit `{head}` (tree `{tree}`) with `cargo run --locked -p xtask --no-default-features -- lite`.

## Files

- `ag-psd-photocraft_bg.wasm` — the complete, uncompressed WASM module. This is the product
  artifact; pass its raw bytes to a consumer. Do not pass the glue, a ZIP, or a compressed part.
- `ag-psd-photocraft.js`, `ag-psd-photocraft.d.ts`, `ag-psd-photocraft_bg.wasm.d.ts` —
  wasm-bindgen 0.2.130's generated ESM glue and types, for direct Engine v1 users.
- `manifest.json`, `SHA256SUMS` — provenance, tool versions, sizes and per-file hashes.
- `LICENSE-MIT`, `LICENSE-APACHE`, `NOTICE`, `ATTRIBUTION.md`, `licenses/OFL-*.txt` — the code
  and the two bundled OFL fonts' licences.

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

## ag-psd raw-byte consumer

The consumer at commit `28abc4eda40322866b55efbfd4f17d4e26c61f5e` detects this module by its
`engine_render_png` export and instantiates it from one uncompressed `Uint8Array`; it does not
read the JS glue. Optional font files are at most 64 MiB each.

## Limits

PSD bytes only (the name is fixed internally), flat PNG export only, CPU compositor, no GUI,
automation interface, panels or command registry. The stored merged composite is never used in
place of a layer-tree redraw. An import that warned about skipped or missing text is refused
instead of exporting a PNG without the redraw. This is not a general-purpose image converter.

## Verification

`cargo run --locked -p xtask --no-default-features -- lite --verify-only <zip path>` re-checks an
existing package offline: hashes, ZIP entries, tool-free ABI shape via Node, and the recorded
acceptance results. `dist/lite/verification.json` is the machine-readable record of the
build-time checks.
"
    )
}

/// Which checks the root command runs, versus which are independent.
fn acceptance_nodes(tools: &Value, sizes: &Value) -> Value {
    json!({
        "automatic": [
            "tool version preflight",
            "clean working tree and no environment overrides",
            "isolated cargo rustc with --cfg photocraft_lite_entry",
            "wasm-bindgen --target web glue and types generation",
            "wasm-opt -Oz final module",
            "final module ABI: imports, exports, externref table, interface and engine versions",
            "generated glue initSync and async init through Node",
            "seven legal local PSD samples: PNG bytes and decoded RGBA",
            "font, text-bounds, visibility, damaged-input, disable and reuse behaviour",
            "ZIP hash sidecar, SHA256SUMS, compression round-trip",
            "verification.json with raw/gzip/Brotli/ZIP sizes"
        ],
        "independent": [
            "same-commit full Web build and its PNG/RGBA comparison, through the real consumer's full-Web runtime adapter (trunk 0.21.14 only for the independent release packaging path; otherwise reported as unavailable)",
            "real ag-psd consumer at commit 28abc4eda40322866b55efbfd4f17d4e26c61f5e in an isolated test directory",
            "cargo test/clippy/layers/wasm/test-corpus for the crates changed",
            "clean-checkout repeat build on a second platform"
        ],
        "tools": tools,
        "sizes": sizes
    })
}

fn abi_stage(stage: &Path) -> Result<Value, String> {
    let out = output(
        Command::new("node").arg(root().join("packaging/lite/abi.mjs")).arg(stage.join(format!("{OUT_NAME}_bg.wasm"))),
        "node packaging/lite/abi.mjs <final module>",
    )?;
    serde_json::from_slice(&out).map_err(|e| format!("ABI host returned invalid JSON: {e}"))
}

fn verify_stage(stage: &Path) -> Result<Value, String> {
    let script = root().join("packaging/lite/verify.mjs");
    let out = output(
        Command::new("node").current_dir(stage).arg(&script).args(["--stage", &stage.to_string_lossy()]),
        "node packaging/lite/verify.mjs --stage <stage>",
    )?;
    serde_json::from_slice(&out).map_err(|e| format!("verification host returned invalid JSON: {e}"))
}

fn plan(version: &str, out: &Path) -> Value {
    json!({
        "command": "lite",
        "mode": "plan",
        "version": version,
        "out": out.to_string_lossy(),
        "zip": out.join(format!("photocraft-lite-{version}.zip")).to_string_lossy(),
        "sidecar": out.join(format!("photocraft-lite-{version}.zip.sha256")).to_string_lossy(),
        "verification": out.join("verification.json").to_string_lossy(),
        "writes": ["dist/lite", "isolated stage under dist/lite/.stage", "cargo target under dist/lite/.target"],
        "publishes": [],
        "dry_run": true
    })
}

/// Entry point: parse flags, preflight, build, package and verify, or verify an existing ZIP.
pub fn run(rest: &[&str]) -> Result<(), String> {
    let version = workspace_version()?;
    let mut out = root().join("dist/lite");
    let mut verify_only: Option<PathBuf> = None;
    let mut plan_only = false;
    let mut i = 0;
    while i < rest.len() {
        match rest[i] {
            "--out" => {
                i += 1;
                out = PathBuf::from(*rest.get(i).ok_or("--out needs a directory")?);
            }
            "--verify-only" => {
                i += 1;
                verify_only = Some(PathBuf::from(*rest.get(i).ok_or("--verify-only needs a zip path")?));
            }
            "--plan" => plan_only = true,
            other => return Err(format!("unknown lite option `{other}`")),
        }
        i += 1;
    }
    if plan_only {
        println!("{}", serde_json::to_string_pretty(&plan(&version, &out)).map_err(|e| e.to_string())?);
        return Ok(());
    }
    if let Some(zip) = verify_only {
        return verify_only_zip(&zip);
    }
    clean_environment()?;
    if out.exists() && fs::read_dir(&out).map_err(|e| format!("read {}: {e}", out.display()))?.next().is_some() {
        let is_default = out == root().join("dist/lite");
        if !is_default {
            return Err(format!("--out must name an empty directory: {}", out.display()));
        }
    }
    let tools = preflight()?;
    fs::create_dir_all(&out).map_err(|e| format!("create {}: {e}", out.display()))?;
    let stage = out.join(".stage");
    let target = out.join(".target");
    fs::create_dir_all(&stage).map_err(|e| format!("create {}: {e}", stage.display()))?;

    // 1. One-off cdylib with the private Lite module, in an isolated target dir.
    let cargo = which("cargo").ok_or("cargo not found on PATH")?;
    let rustc_log = output(
        Command::new(&cargo)
            .current_dir(root())
            .args([
                "rustc",
                "--locked",
                "-p",
                "photocraft-io",
                "--lib",
                "--crate-type",
                "cdylib",
                "--target",
                "wasm32-unknown-unknown",
                "--profile",
                "lite",
                "--features",
                "lite-bindings",
                "--message-format=json",
                "--target-dir",
            ])
            .arg(&target)
            .args(["--", "--cfg", "photocraft_lite_entry"]),
        "cargo rustc (Lite cdylib)",
    )?;
    let artifact = compiler_artifact(&rustc_log, "photocraft_io")?;
    let cargo_wasm = read(&artifact)?;

    // 2. wasm-bindgen web glue with the exact out-name the consumer requires.
    let bindgen = &tools.iter().find(|t| t.name == "wasm-bindgen").ok_or("wasm-bindgen tool missing")?.path;
    exec(Command::new(bindgen).args(["--target", "web", "--out-name", OUT_NAME, "--out-dir"]).arg(&stage).arg(&artifact), "wasm-bindgen --target web")?;
    let glue_wasm = read(&stage.join(format!("{OUT_NAME}_bg.wasm")))?;

    // 3. Optimize the bound module; the product is only the optimized bytes, under the same name.
    let wasm_opt = &tools.iter().find(|t| t.name == "wasm-opt").ok_or("wasm-opt tool missing")?.path;
    let optimized = stage.join("final.wasm");
    exec(
        Command::new(wasm_opt)
            .arg(stage.join(format!("{OUT_NAME}_bg.wasm")))
            .args([
                "-Oz",
                "--enable-bulk-memory",
                "--enable-nontrapping-float-to-int",
                "--enable-sign-ext",
                "--enable-multivalue",
                "--enable-reference-types",
                "--strip-debug",
                "--strip-producers",
                "-o",
            ])
            .arg(&optimized),
        "wasm-opt -Oz (final Lite module)",
    )?;
    let final_wasm = read(&optimized)?;
    fs::write(stage.join(format!("{OUT_NAME}_bg.wasm")), &final_wasm).map_err(|e| format!("write final module: {e}"))?;

    // 4. Compression data (gzip level 9 without timestamp, Brotli q11/lgwin24) via Node zlib,
    //    plus the ZIP sidecar and verification records.
    let sizes = write_compression(&stage, &cargo_wasm, &glue_wasm)?;
    let abi = abi_stage(&stage)?;
    let verification = verify_stage(&stage)?;
    let head = git(&["rev-parse", "HEAD"])?;
    let tree = git(&["rev-parse", "HEAD^{tree}"])?;
    let tools_value = tools_value(&tools);
    let acceptance = acceptance_nodes(&tools_value, &sizes);
    let record_without_zip = |zip: Value, sizes_for_record: Value| {
        json!({
            "schema": 1,
            "version": version,
            "head": head,
            "tree": tree,
            "zip": zip,
            "cargoWasm": { "bytes": cargo_wasm.len(), "sha256": digest(&cargo_wasm) },
            "glueWasm": { "bytes": glue_wasm.len(), "sha256": digest(&glue_wasm) },
            "finalWasm": { "bytes": final_wasm.len(), "sha256": digest(&final_wasm) },
            "sizes": sizes_for_record,
            "abi": abi,
            "acceptance": json!({ "automatic": acceptance["automatic"], "independent": acceptance["independent"], "tools": acceptance["tools"], "sizes": sizes_for_record }),
            "verification": verification,
        })
    };
    // The SHA256SUMS inside the ZIP is a deterministic function of the ZIP's own size/hash, so
    // compute that pair by iteration before either the ZIP or its sidecar is written.
    let zip_path = out.join(format!("photocraft-lite-{version}.zip"));
    let mut zip_info = json!({ "bytes": 8762500u64, "sha256": "0000000000000000000000000000000000000000000000000000000000000000" });
    let (mut zip, mut converged) = (Vec::new(), false);
    for _ in 0..8 {
        let files = package_files(&stage, &version, &head, &tree, &tools_value)?;
        zip = zip_store(&files);
        let next = json!({ "bytes": zip.len(), "sha256": digest(&zip) });
        converged = next == zip_info;
        if converged {
            break;
        }
        zip_info = next;
    }
    if !converged {
        return Err("ZIP size/hash fixed point did not converge".into());
    }
    let mut sizes_for_record = sizes.clone();
    sizes_for_record["zip"] = zip_info.clone();
    let record = record_without_zip(zip_info.clone(), sizes_for_record);
    fs::write(&zip_path, &zip).map_err(|e| format!("write {}: {e}", zip_path.display()))?;
    let sidecar = out.join(format!("photocraft-lite-{version}.zip.sha256"));
    fs::write(&sidecar, format!("{}  {}\n", digest(&zip), zip_path.file_name().unwrap_or_default().to_string_lossy()))
        .map_err(|e| format!("write {}: {e}", sidecar.display()))?;
    let vpath = out.join("verification.json");
    fs::write(&vpath, format!("{}\n", serde_json::to_string_pretty(&record).map_err(|e| e.to_string())?))
        .map_err(|e| format!("write {}: {e}", vpath.display()))?;
    println!("PhotoCraft Lite {version}: {}", zip_path.display());
    println!("  {} bytes, sha256 {}", zip.len(), digest(&zip));
    println!("  verification: {}", vpath.display());
    Ok(())
}

fn tools_value(tools: &[Tool]) -> Value {
    Value::Object(tools.iter().map(|t| (t.name.to_string(), Value::String(t.version.clone()))).collect())
}

fn preflight() -> Result<Vec<Tool>, String> {
    Ok(vec![
        tool("rustc", &["--version"], RUST_VERSION, "rustup toolchain install 1.100.0")?,
        tool("cargo", &["--version"], RUST_VERSION, "rustup toolchain install 1.100.0")?,
        tool("wasm-bindgen", &["--version"], WASM_BINDGEN_VERSION, "cargo install wasm-bindgen-cli --version 0.2.130 --locked")?,
        tool("wasm-opt", &["--version"], WASM_OPT_VERSION, "install Binaryen 123 (wasm-opt version 123)")?,
        tool("node", &["--version"], "v", "install Node.js (a fixed version; see packaging/lite/README.md)")?,
    ])
}

/// gzip/Brotli transport data: written to the private stage, never shipped as extra assets.
fn write_compression(stage: &Path, cargo_wasm: &[u8], glue_wasm: &[u8]) -> Result<Value, String> {
    let script = root().join("packaging/lite/compress.mjs");
    let out = output(Command::new("node").arg(&script).arg(stage.join("final.wasm")).arg(stage.join("compression")), "node packaging/lite/compress.mjs")?;
    let mut v: Value = serde_json::from_slice(&out).map_err(|e| format!("compression host returned invalid JSON: {e}"))?;
    v["cargoRaw"] = json!({ "bytes": cargo_wasm.len(), "sha256": digest(cargo_wasm) });
    v["glueRaw"] = json!({ "bytes": glue_wasm.len(), "sha256": digest(glue_wasm) });
    v["zip"] = Value::Null; // filled in after packaging
    Ok(v)
}

/// `--verify-only <zip>`: offline, no build, no tool preflight other than Node.
fn verify_only_zip(zip_path: &Path) -> Result<(), String> {
    let zip = read(zip_path)?;
    let sidecar = zip_path.with_extension("zip.sha256");
    let expected = fs::read_to_string(&sidecar).map_err(|e| format!("read {}: {e}", sidecar.display()))?;
    let hash = digest(&zip);
    let name = zip_path.file_name().and_then(OsStr::to_str).unwrap_or("");
    if expected.trim() != format!("{hash}  {name}") {
        return Err(format!("ZIP sidecar mismatch: expected {hash}  {name}, got {:?}", expected.trim()));
    }
    // Parse the store-only ZIP: check CRCs, names, SHA256SUMS and manifest.
    let entries = unzip_store(&zip)?;
    let prefix = format!("photocraft-lite-{}/", workspace_version()?);
    if !entries.keys().all(|k| k.starts_with(&prefix)) {
        return Err("ZIP has entries outside the package root".into());
    }
    let sums = entries.get(&format!("{prefix}SHA256SUMS")).ok_or("ZIP lacks SHA256SUMS")?;
    let sums_text = String::from_utf8_lossy(sums);
    for line in sums_text.lines() {
        let (h, f) = line.split_once("  ").ok_or("bad SHA256SUMS line")?;
        let data = entries.get(&format!("{prefix}{f}")).ok_or_else(|| format!("SHA256SUMS names a missing file: {f}"))?;
        if digest(data) != h {
            return Err(format!("SHA256SUMS mismatch for {f}"));
        }
    }
    for name in entries.keys() {
        if name.ends_with("SHA256SUMS") {
            continue;
        }
        let rel = name.strip_prefix(&prefix).unwrap_or(name);
        if !sums_text.lines().any(|l| l.ends_with(&format!("  {rel}"))) {
            return Err(format!("ZIP file not covered by SHA256SUMS: {rel}"));
        }
    }
    let wasm = entries.get(&format!("{prefix}{OUT_NAME}_bg.wasm")).ok_or("ZIP lacks the final WASM")?;
    let manifest: Value = serde_json::from_slice(entries.get(&format!("{prefix}manifest.json")).ok_or("ZIP lacks manifest.json")?)
        .map_err(|e| format!("bad manifest.json: {e}"))?;
    if manifest["schema"] != 1 || manifest["interface"] != 1 || manifest["version"] != workspace_version()? {
        return Err("manifest.json has the wrong schema, interface or version".into());
    }
    let wasm_rel = format!("{OUT_NAME}_bg.wasm");
    let wasm_sum = sums_text
        .lines()
        .find(|l| l.ends_with(&format!("  {wasm_rel}")))
        .and_then(|l| l.split_once("  ").map(|(h, _)| h))
        .ok_or("SHA256SUMS does not cover the final WASM")?;
    if digest(wasm) != wasm_sum {
        return Err("final WASM does not match SHA256SUMS".into());
    }
    // Node checks the final module's ABI without any network or installed dependency.
    let mut child = Command::new("node")
        .arg(root().join("packaging/lite/abi.mjs"))
        .arg("--stdin")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .map_err(|e| format!("node abi.mjs: {e}"))?;
    child.stdin.as_mut().ok_or("no stdin")?.write_all(wasm).map_err(|e| format!("write to abi.mjs: {e}"))?;
    let out = child.wait_with_output().map_err(|e| format!("node abi.mjs: {e}"))?;
    if !out.status.success() {
        return Err(format!("ABI verification failed: {}", String::from_utf8_lossy(&out.stderr)));
    }
    println!("{}: OK ({} bytes, sha256 {hash})", zip_path.display(), zip.len());
    println!("{}", String::from_utf8_lossy(&out.stdout).trim());
    Ok(())
}

/// Read our own store-only ZIP format back (local headers, no data descriptors).
fn unzip_store(zip: &[u8]) -> Result<BTreeMap<String, Vec<u8>>, String> {
    let mut entries = BTreeMap::new();
    let mut i = 0usize;
    while i + 4 <= zip.len() && &zip[i..i + 4] == b"PK\x03\x04" {
        let u16 = |p: usize| u16::from_le_bytes([zip[p], zip[p + 1]]);
        let u32 = |p: usize| u32::from_le_bytes([zip[p], zip[p + 1], zip[p + 2], zip[p + 3]]);
        if i + 30 > zip.len() {
            return Err("truncated ZIP local header".into());
        }
        let method = u16(i + 8);
        let crc = u32(i + 14);
        let size = u32(i + 18) as usize;
        let name_len = u16(i + 26) as usize;
        let extra_len = u16(i + 28) as usize;
        let start = i + 30 + name_len + extra_len;
        if method != 0 || start + size > zip.len() {
            return Err("unexpected ZIP compression or truncated entry".into());
        }
        let name = String::from_utf8(zip[i + 30..i + 30 + name_len].to_vec()).map_err(|e| format!("bad ZIP name: {e}"))?;
        if name.contains("..") || name.starts_with('/') {
            return Err(format!("unsafe ZIP path: {name}"));
        }
        let data = zip[start..start + size].to_vec();
        if crc32(&data) != crc {
            return Err(format!("ZIP CRC mismatch for {name}"));
        }
        entries.insert(name, data);
        i = start + size;
    }
    if entries.is_empty() {
        return Err("ZIP has no entries".into());
    }
    Ok(entries)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn zip_roundtrip_is_deterministic_and_checked() {
        let mut files = BTreeMap::new();
        files.insert("pkg/b.txt".to_string(), b"two".to_vec());
        files.insert("pkg/a.txt".to_string(), b"one".to_vec());
        let zip = zip_store(&files);
        assert_eq!(zip, zip_store(&files));
        let back = unzip_store(&zip).unwrap();
        assert_eq!(back, files);
    }

    #[test]
    fn crc32_known_vector() {
        assert_eq!(crc32(b"123456789"), 0xcbf4_3926);
    }
}
