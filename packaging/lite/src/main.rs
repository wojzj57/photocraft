//! Portable PhotoCraft Lite packager: one independent command for a trusted PhotoCraft source.
//!
//! Copy this whole directory to another project. The only product input is `--source`; all
//! adaptation happens in a private temporary copy, never in the source tree. The kit's own
//! Cargo lock is separate from the product's lock. No GitHub, Orca, remote, preview, Photoshop,
//! ag-psd checkout, old package or machine-specific path is used.

mod kit;
mod package;
#[path = "paths.rs"]
mod paths;
mod source;
mod support;

use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;

use serde_json::{Value, json};

use kit::{OUT_NAME, RUST_VERSION, WASM_BINDGEN_VERSION, WASM_OPT_VERSION};
use paths::{Root, delivery_gate, parent_configs, roots};
use support::{Tool, absolute, clean_environment, clean_host_cargo_config, digest, exec, json_pretty, output, read, tool, tools_value, which, write};

fn usage() -> String {
    format!(
        "photocraft-lite-packager {}\n\
         usage: cargo run --locked --manifest-path <kit>/Cargo.toml -- [--source <source dir> --out <new dir>]\n\
         \x20                                                       [--verify-only <zip> [--source <dir>] [--require-report]]\n\
         \x20                                                       [--plan] [--offline] [--target-dir <dir>]\n\
         --source is required for a build and --out must be new or empty; --verify-only alone needs no\n\
         source or report. With --source it strictly checks verification.json too (--require-report\n\
         is then implied). Each single-value option may appear at most once.",
        env!("CARGO_PKG_VERSION")
    )
}

struct Args {
    source: Option<PathBuf>,
    out: Option<PathBuf>,
    verify_only: Option<PathBuf>,
    require_report: bool,
    plan: bool,
    offline: bool,
    target_dir: Option<PathBuf>,
}

fn args() -> Result<Args, String> {
    let raw: Vec<String> = std::env::args().skip(1).collect();
    let mut a = Args { source: None, out: None, verify_only: None, require_report: false, plan: false, offline: false, target_dir: None };
    let mut i = 0;
    while i < raw.len() {
        let next = |i: usize, flag: &str| -> Result<PathBuf, String> {
            let v = raw.get(i + 1).ok_or_else(|| format!("{flag} needs an argument"))?;
            Ok(PathBuf::from(v))
        };
        // Q-05: a duplicate single-value flag must not silently replace the earlier value.
        let once = |set: bool, flag: &str| -> Result<(), String> { if set { Err(format!("duplicate option {flag}")) } else { Ok(()) } };
        match raw[i].as_str() {
            "--source" => {
                once(a.source.is_some(), "--source")?;
                a.source = Some(next(i, "--source")?);
            }
            "--out" => {
                once(a.out.is_some(), "--out")?;
                a.out = Some(next(i, "--out")?);
            }
            "--verify-only" => {
                once(a.verify_only.is_some(), "--verify-only")?;
                a.verify_only = Some(next(i, "--verify-only")?);
            }
            "--require-report" => {
                once(a.require_report, "--require-report")?;
                a.require_report = true;
            }
            "--plan" => {
                once(a.plan, "--plan")?;
                a.plan = true;
            }
            "--offline" => {
                once(a.offline, "--offline")?;
                a.offline = true;
            }
            "--target-dir" => {
                once(a.target_dir.is_some(), "--target-dir")?;
                a.target_dir = Some(next(i, "--target-dir")?);
            }
            other => return Err(format!("unknown option `{other}`\n{}", usage())),
        }
        i += if ["--require-report", "--plan", "--offline"].contains(&raw[i].as_str()) { 1 } else { 2 };
    }
    Ok(a)
}

/// A clean Git checkout's `.cargo/config.toml` front image (from HEAD blobs), or the audited
/// source's own config. On Windows `core.autocrlf=true` the worktree copy is CRLF but the
/// committed blob is LF; both spellings of the same audited config are accepted as a cwd,
/// while any other parent configuration is still refused for the tool's own Cargo build.
fn source_cargo_configs(a: &Args, compat: &Value) -> Vec<Vec<u8>> {
    let mut out = Vec::new();
    if let Some(source) = a.source.as_deref().and_then(|s| absolute(s).ok()) {
        if let Ok(data) = read(&source.join(".cargo/config.toml")) {
            out.push(data);
        }
        if let Ok(head) = git_blob(&source, "HEAD:.cargo/config.toml") {
            out.push(head);
        }
    }
    // The declared front image is a hash, not the file's bytes. The kit carries the same
    // audited LF bytes; both LF and CRLF spellings are generated below. `--require-report`
    // without `--source` still has a candidate for a clean cwd and for a checkout root.
    if compat["inputs"].as_array().is_some_and(|a| a.iter().any(|r| r["front"][".cargo/config.toml"].is_string()))
        && let Ok(data) = read(&kit::resource("binding/cargo-config.toml"))
    {
        out.push(data);
    }
    let mut variants = Vec::new();
    for data in out {
        if !variants.contains(&data) {
            variants.push(data.clone());
        }
        let lf = data.iter().copied().filter(|&b| b != b'\r').collect::<Vec<u8>>();
        let crlf = {
            let mut v = Vec::with_capacity(data.len() * 2);
            for &b in &lf {
                if b == b'\n' {
                    v.push(b'\r');
                }
                v.push(b);
            }
            v
        };
        for v in [lf, crlf] {
            if !variants.contains(&v) {
                variants.push(v);
            }
        }
    }
    variants
}

fn git_blob(source: &Path, spec: &str) -> Result<Vec<u8>, String> {
    let out = std::process::Command::new("git")
        .args(["--no-optional-locks", "--no-lazy-fetch", "-C"])
        .arg(source)
        .args(["show", spec])
        .output()
        .map_err(|_| "git: failed to spawn".to_string())?;
    if out.status.success() { Ok(out.stdout) } else { Err("git show failed".into()) }
}

fn preflight(offline: bool) -> Result<Vec<Tool>, String> {
    let spec = kit::tools_spec()?;
    let rust = spec["rust"].as_str().unwrap_or(RUST_VERSION);
    let mut tools = vec![
        tool("rustc", &["--version"], rust, &format!("rustup toolchain install {rust}"))?,
        tool("cargo", &["--version"], rust, &format!("rustup toolchain install {rust}"))?,
        tool("wasm-bindgen", &["--version"], WASM_BINDGEN_VERSION, &format!("cargo install wasm-bindgen-cli --version {WASM_BINDGEN_VERSION} --locked"))?,
        tool("wasm-opt", &["--version"], WASM_OPT_VERSION, "install Binaryen 123 (wasm-opt version 123)")?,
    ];
    let node = tool("node", &["--version"], "v", "install Node.js >= 22 with zlib.brotliCompressSync and ES modules")?;
    let (major, _, _) = kit::node_version(&node.version)?;
    if major < kit::NODE_MIN_VERSION {
        return Err(format!("Node.js >= {} is required, got {}", kit::NODE_MIN_VERSION, node.version));
    }
    tools.push(node);
    let git = tool("git", &["--version"], "git version ", "install Git >= 2.40")?;
    let (gm, gn) = kit::git_version(&git.version)?;
    if (gm, gn) < kit::GIT_MIN_VERSION {
        return Err(format!("Git >= {}.{} is required, got {}", kit::GIT_MIN_VERSION.0, kit::GIT_MIN_VERSION.1, git.version));
    }
    tools.push(git);
    if offline {
        eprintln!("offline mode: the product cargo rustc uses --offline --locked");
    }
    Ok(tools)
}

/// Build the one-off cdylib from the private copy; return the three WASM stages.
type WasmStages = (Vec<u8>, Vec<u8>, Vec<u8>);

fn build(copy: &Path, target: &Path, stage: &Path, tools: &[Tool], offline: bool, private: &[Root]) -> Result<WasmStages, String> {
    let cargo = which("cargo").ok_or("cargo not found on PATH")?;
    let mut cmd = Command::new(&cargo);
    cmd.current_dir(copy).args([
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
    ]);
    if offline {
        cmd.arg("--offline");
    }
    // Keep the flag and its value adjacent; Cargo rejects an intervening --offline.
    cmd.args(["--target-dir"]).arg(target);
    // A separate matching target-cfg key keeps the audited triple/cfg flags and applies
    // the remapping to every dependency's rustc call, not only the final crate.
    cmd.args(["--config", &paths::config_argument(private)?]);
    cmd.args(["--", "--cfg", "photocraft_lite_entry"]);
    let log = output(&mut cmd, "cargo rustc (isolated Lite cdylib)")?;
    let artifact = compiler_artifact(&log, "photocraft_io", target)?;
    let cargo_wasm = read(&artifact)?;

    let bindgen = &tools.iter().find(|t| t.name == "wasm-bindgen").ok_or("wasm-bindgen tool missing")?.path;
    exec(Command::new(bindgen).args(["--target", "web", "--out-name", OUT_NAME, "--out-dir"]).arg(stage).arg(&artifact), "wasm-bindgen --target web")?;
    let glue_wasm = read(&stage.join(format!("{OUT_NAME}_bg.wasm")))?;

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
    write(&stage.join(format!("{OUT_NAME}_bg.wasm")), &final_wasm)?;
    // An isolated ESM context: never inherit a host project's CommonJS setting.
    write(&stage.join("package.json"), b"{\"type\":\"module\"}\n")?;
    Ok((cargo_wasm, glue_wasm, final_wasm))
}

fn compiler_artifact(log: &[u8], crate_name: &str, target: &Path) -> Result<PathBuf, String> {
    let mut found = None;
    for line in String::from_utf8_lossy(log).lines() {
        let Ok(v) = serde_json::from_str::<Value>(line) else { continue };
        if v["reason"] != "compiler-artifact" || v["target"]["name"] != crate_name || !v["package_id"].as_str().unwrap_or("").contains("photocraft-io") {
            continue;
        }
        for f in v["filenames"].as_array().unwrap_or(&vec![]).iter() {
            if let Some(s) = f.as_str()
                && s.ends_with(".wasm")
            {
                let p = PathBuf::from(s);
                if !p.starts_with(target) || found.is_some() {
                    return Err("compiler-artifact is not this invocation's unique WASM".into());
                }
                found = Some(p);
            }
        }
    }
    found.ok_or_else(|| "cargo rustc emitted no .wasm compiler-artifact for photocraft_io".into())
}

fn abi_stage(stage: &Path) -> Result<Value, String> {
    let out = output(Command::new("node").arg(kit::script("abi.mjs")?).arg(stage.join(format!("{OUT_NAME}_bg.wasm"))), "node abi.mjs <final module>")?;
    serde_json::from_slice(&out).map_err(|e| format!("ABI host returned invalid JSON: {e}"))
}

fn verify_stage(stage: &Path, copy: &Path) -> Result<Value, String> {
    let out = output(
        Command::new("node")
            .current_dir(stage)
            .arg(kit::script("verify.mjs")?)
            .args(["--stage"])
            .arg(stage)
            .args(["--samples"])
            .arg(kit::resource("fixtures"))
            .args(["--fonts"])
            .arg(copy.join("assets/fonts")),
        "node verify.mjs (offline acceptance host)",
    )?;
    serde_json::from_slice(&out).map_err(|e| format!("verification host returned invalid JSON: {e}"))
}

/// Assemble the CLI from audited kit resources and this build's fresh glue/WASM in an
/// isolated directory, then really exercise the public commands with Node processes.
/// No script from an external package is ever read or executed here.
fn cli_smoke(stage: &Path, kit: &Path, version: &str, wasm: &[u8]) -> Result<Value, String> {
    let out = output(
        Command::new("node").arg(kit::script("cli-smoke.mjs")?).args(["--stage"]).arg(stage).args(["--kit"]).arg(kit).args(["--version", version]),
        "node cli-smoke.mjs (offline CLI acceptance host)",
    )?;
    let v: Value = serde_json::from_slice(&out).map_err(|e| format!("CLI smoke host returned invalid JSON: {e}"))?;
    package::assert_cli_acceptance(&v, wasm, version)?;
    Ok(v)
}

fn compression(stage: &Path, cargo_wasm: &[u8], glue_wasm: &[u8]) -> Result<Value, String> {
    let out = output(Command::new("node").arg(kit::script("compress.mjs")?).arg(stage.join("final.wasm")).arg(stage.join("compression")), "node compress.mjs")?;
    let mut v: Value = serde_json::from_slice(&out).map_err(|e| format!("compression host returned invalid JSON: {e}"))?;
    v["cargoRaw"] = json!({ "bytes": cargo_wasm.len(), "sha256": digest(cargo_wasm) });
    v["glueRaw"] = json!({ "bytes": glue_wasm.len(), "sha256": digest(glue_wasm) });
    Ok(v)
}

/// Check the kit's own fixtures/fonts are the audited bytes.
fn check_assets() -> Result<(), String> {
    let sums = fs::read_to_string(kit::resource("fixtures/SHA256SUMS")).map_err(|e| format!("read fixtures/SHA256SUMS: {e}"))?;
    for line in sums.lines() {
        let (h, f) = line.split_once("  ").ok_or("bad fixture SHA256SUMS line")?;
        let p = kit::resource(&format!("fixtures/{f}"));
        let got = digest(&read(&p)?);
        if got != h {
            return Err(format!("fixture {f} hash mismatch: expected {h}, got {got}"));
        }
    }
    Ok(())
}

/// Check the private snapshot's fonts/licences are the audited bytes.
fn check_input_assets(compat: &Value, copy: &Path) -> Result<(), String> {
    let expected = compat["inputFonts"].as_object().ok_or("compat.toml lacks inputFonts")?;
    for (name, h) in expected {
        let p = copy.join("assets/fonts").join(name);
        let got = digest(&read(&p)?);
        if got != h.as_str().unwrap_or("") {
            return Err(format!("input font/licence {name} differs from the audited bytes"));
        }
    }
    Ok(())
}

fn run_build(a: &Args, compat: &Value, kit_sha: &str) -> Result<(), String> {
    let source = a.source.as_deref().ok_or("--source <dir> is required for a build")?;
    let out = a.out.as_deref().ok_or("--out <new or empty dir> is required for a build")?;
    let source = absolute(source)?;
    let out = absolute(out)?;
    let kit = kit::kit_dir();
    source::check_paths(&kit, &source, &out, None)?;
    support::plain_dir(&source)?;
    if out.exists() {
        support::plain_dir(&out)?;
        if fs::read_dir(&out).map_err(|e| format!("read {}: {e}", out.display()))?.next().is_some() {
            return Err(format!("--out must name a new or empty directory: {}", out.display()));
        }
    }
    clean_environment()?;
    paths::environment_preflight()?;
    // `--source` root's audited `.cargo/config.toml` may be the cwd (the thin forwarder and
    // CI both invoke from the checkout); no other parent configuration is accepted.
    clean_host_cargo_config(Some(&read(&source.join(".cargo/config.toml"))?))?;
    let tools = preflight(a.offline)?;
    let tools_value = tools_value(&tools);
    check_assets()?;
    // The kit's own fixtures do not depend on the input; the input fonts/licences are
    // audited on the private copy below, whose bytes are exactly the trusted blob contents
    // even when the original checkout uses core.autocrlf=true.

    // Keep the private area on the external output's filesystem when possible so the final
    // exclusive move is atomic. Prefer a neutral parent: a host project's own Cargo.toml
    // must not sit above the private product copy, and a cross-drive output falls back to
    // the system temp directory (the final move is then a checked copy, not a rename).
    let out_parent = out.parent().unwrap_or(Path::new("."));
    fs::create_dir_all(out_parent).map_err(|e| format!("create {}: {e}", out_parent.display()))?;
    let parent = if source::check_no_parent_workspace(&out_parent.join("source")).is_ok() { out_parent.to_path_buf() } else { std::env::temp_dir() };
    let mut entropy = |bytes: &mut [u8]| getrandom::getrandom(bytes).map_err(|e| e.to_string());
    let work = support::private_work_area(&parent, &mut entropy).or_else(|(msg, fallback)| {
        // The neutral parent can fail for filesystem reasons (for example a cross-drive
        // output). Only that first creation attempt falls back to the system temp directory;
        // an entropy failure or exhausted collisions must never be swallowed here.
        if fallback { support::private_work_area(&std::env::temp_dir(), &mut entropy).map_err(|(msg, _)| msg) } else { Err(msg) }
    })?;
    let area = absolute(work.0.path())?;
    let same_fs = area.starts_with(out_parent);
    // The private work area never overlaps the kit, input or external output.
    source::check_paths(&kit, &source, &out, Some(&area))?;
    let copy = area.join("source");
    let target = area.join("target");
    let stage = area.join("stage");
    let result = area.join("result");
    fs::create_dir_all(&stage).map_err(|e| format!("create stage: {e}"))?;
    fs::create_dir_all(&result).map_err(|e| format!("create result: {e}"))?;
    source::check_no_parent_workspace(&copy)?;
    let src = source::prepare(&source, &copy, compat)?;
    check_input_assets(compat, &copy)?;
    source::preflight_cargo(&copy, a.offline)?;
    // Build-only in-memory roots: no compat, report, recipe or external file keeps them.
    let private = roots(&copy, &area, &target, &kit, &source, &out)?;
    let cargo_home = std::env::var_os("CARGO_HOME").map(PathBuf::from).map(|p| if p.is_absolute() { p } else { copy.join(p) }).unwrap_or_else(|| {
        std::env::var_os("USERPROFILE").or_else(|| std::env::var_os("HOME")).map(|h| PathBuf::from(h).join(".cargo")).unwrap_or_else(std::env::temp_dir)
    });
    parent_configs(&copy, &cargo_home)?;
    let (cargo_wasm, glue_wasm, final_wasm) = build(&copy, &target, &stage, &tools, a.offline, &private)?;
    let abi = abi_stage(&stage)?;
    let verification = verify_stage(&stage, &copy)?;
    package::assert_verification(&verification, &final_wasm, &abi)?;
    let cli_acceptance = cli_smoke(&stage, &kit, &src.version, &final_wasm)?;
    let mut sizes = compression(&stage, &cargo_wasm, &glue_wasm)?;

    // The ZIP's own hash is external (sidecar + verification.json), so there is no circular write.
    let recipe_sha = compat["recipeSha256"].as_str().ok_or("compat.toml lacks recipeSha256")?;
    let files = package::package_files(&stage, &copy, &src, &tools_value, kit_sha, recipe_sha)?;
    let zip_name = format!("photocraft-lite-{}.zip", src.version);
    let zip = package::zip_store(&files)?;
    let sidecar = format!("{}  {zip_name}\n", digest(&zip));
    let zip_info = json!({ "bytes": zip.len(), "sha256": digest(&zip) });
    sizes["zip"] = zip_info.clone();
    let rec = package::record(&package::RecordParts {
        source: &src,
        kit_sha,
        recipe_sha,
        zip_info: &zip_info,
        sizes: &sizes,
        cargo_wasm: &cargo_wasm,
        glue_wasm: &glue_wasm,
        final_wasm: &final_wasm,
        abi: &abi,
        verification: &verification,
        cli_acceptance: &cli_acceptance,
        tools: &tools_value,
    })?;

    // Serialize the two external files once and check those exact buffers together with
    // all 17 actual package bytes. Nothing outside the private area is created on a hit.
    let report = json_pretty(&rec)?;
    delivery_gate(&files, sidecar.as_bytes(), &report, &private)?;

    // Commit to the external output only after the complete result has been assembled.
    let zip_path = result.join(&zip_name);
    write(&zip_path, &zip)?;
    write(&result.join(format!("{zip_name}.sha256")), sidecar.as_bytes())?;
    write(&result.join("verification.json"), &report)?;
    let readback = package::verify_only(&zip_path, None, true, compat)?;
    if readback["ok"] != true {
        return Err("delivered result failed its own read-back".into());
    }
    fs::create_dir_all(&out).map_err(|e| format!("create {}: {e}", out.display()))?;
    // Exclusive delivery on one filesystem, or a checked cross-filesystem copy.
    for name in [format!("photocraft-lite-{}.zip", src.version), format!("photocraft-lite-{}.zip.sha256", src.version), "verification.json".to_string()] {
        let to = out.join(&name);
        if to.exists() {
            return Err(format!("output target appeared while building: {}", to.display()));
        }
        if same_fs {
            fs::rename(result.join(&name), &to).map_err(|e| format!("move {} to {}: {e}", name, to.display()))?;
        } else {
            fs::copy(result.join(&name), &to).map_err(|e| format!("copy {} to {}: {e}", name, to.display()))?;
        }
    }
    println!("PhotoCraft Lite {}: {}", src.version, zip_name);
    println!("  {} bytes, sha256 {}", zip.len(), digest(&zip));
    println!("  source: {} / {:?} / {}", src.kind, src.commit, src.content_sha);
    println!(
        "  verification: verification.json / {} WASM checks, {} CLI checks passed",
        verification["checks"].as_array().map(|a| a.len()).unwrap_or(0),
        cli_acceptance["checks"].as_array().map(|a| a.len()).unwrap_or(0)
    );
    Ok(())
}

fn main() {
    let result = (|| -> Result<(), String> {
        let compat = kit::load_compat()?;
        let kit_sha = kit::check_kit(&compat)?;
        let a = args()?;
        if let Some(zip) = &a.verify_only {
            if a.plan || a.out.is_some() || a.target_dir.is_some() {
                return Err("--verify-only cannot be combined with --plan, --out or --target-dir".into());
            }
            // Q-05: strict CI verification must not inherit build-changing environment overrides.
            // The kit's own ABI host is the only script run; no code or script from the external
            // package is executed. Strict report checking without --source uses the recipe's
            // audited Cargo config front image to validate the caller's cwd.
            if a.source.is_some() || a.require_report {
                clean_environment()?;
                if !source_cargo_configs(&a, &compat).iter().any(|c| clean_host_cargo_config(Some(c)).is_ok()) {
                    return Err("parent Cargo configuration is not the audited source/front image".into());
                }
            }
            let v = package::verify_only(&absolute(zip)?, a.source.as_deref(), a.require_report, &compat)?;
            println!("{}", String::from_utf8_lossy(&json_pretty(&v)?).trim());
            return Ok(());
        }
        if a.require_report {
            return Err("--require-report is only meaningful with --verify-only".into());
        }
        if a.plan {
            clean_environment()?;
            clean_host_cargo_config(Some(&read(&absolute(a.source.as_deref().ok_or("--plan needs --source")?)?.join(".cargo/config.toml"))?))?;
            let source = a.source.as_deref().ok_or("--plan needs --source")?;
            let out = a.out.as_deref().unwrap_or(Path::new("."));
            let v = source::plan(source, out, &compat)?;
            println!("{}", String::from_utf8_lossy(&json_pretty(&v)?).trim());
            return Ok(());
        }
        run_build(&a, &compat, &kit_sha)
    })();
    if let Err(e) = result {
        eprintln!("error: {e}");
        std::process::exit(1);
    }
}
