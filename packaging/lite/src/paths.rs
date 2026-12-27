//! Build-time private path remapping, preflight guards and delivery-byte scanning.
//!
//! This module is only used by a new build. `--plan`, bare `--verify-only` and strict
//! report verification keep their original boundaries and never consult a build machine's
//! private roots. The root list lives in memory; it is never written to a report, recipe,
//! compatibility file, command record or source copy.

use std::collections::{BTreeMap, BTreeSet};
use std::path::{Path, PathBuf};
use std::process::Command;

use serde_json::Value;
use toml::Value as Toml;

use crate::support::{absolute, read};

/// Fixed virtual destinations. They never contain `=`, a drive letter, a machine-specific
/// path or a component of a real root.
#[allow(dead_code)]
const VIRTUAL: &[&str] = &["/pc/cargo", "/pc/sys", "/pc/work", "/pc/src", "/pc/build"];

/// A single private root and its fixed virtual destination category.
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct Root {
    pub spelling: String,
    pub category: &'static str,
    pub to: &'static str,
}

/// A root spelling considered too ambiguous or unsafe to remap.
fn bad_root(text: &str) -> Result<(), String> {
    if text.is_empty() || text.contains('\0') || text.chars().any(|c| c.is_control()) {
        return Err("empty or control-character private root".into());
    }
    for part in text.split(['/', '\\']) {
        if part == "." || part == ".." {
            return Err("ambiguous private root component".into());
        }
    }
    // Only absolute roots are accepted: a drive root, extended drive path, UNC path,
    // POSIX absolute path or a Windows drive with a forward-slash spelling.
    let absolute = text.starts_with('/')
        || text.starts_with("\\\\")
        || text.starts_with("//")
        || text.chars().next().is_some_and(|c| c.is_ascii_alphabetic()) && text.as_bytes().get(1) == Some(&b':');
    if !absolute {
        return Err("private root is not absolute".into());
    }
    if text.len() > 1024 {
        return Err("private root is too long".into());
    }
    Ok(())
}

/// Normalize Windows spelling for comparison: lowercase ASCII, `/` and `\` equivalent,
/// duplicate separators collapsed and trailing separators removed. Unicode is preserved.
fn fold(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    for c in text.chars() {
        let c = if c == '\\' { '/' } else { c.to_ascii_lowercase() };
        if c == '/' && out.ends_with('/') {
            continue;
        }
        out.push(c);
    }
    while out.ends_with('/') {
        out.pop();
    }
    out
}

/// True when `needle` is a whole path-component prefix of `haystack` or equal to it.
fn component_prefix(haystack: &str, needle: &str) -> bool {
    if !haystack.starts_with(needle) {
        return false;
    }
    let rest = &haystack[needle.len()..];
    rest.is_empty() || rest.starts_with('/') || rest.starts_with('\\')
}

/// Additional Windows spellings: extended drive prefixes, ordinary/extended UNC and
/// the drive-letter case variants needed for `env!` constants and generated text.
fn windows_variants(text: &str) -> Vec<String> {
    let mut out = vec![text.to_string()];
    let swapped = text.replace('\\', "/");
    if swapped != text {
        out.push(swapped);
    }
    if let Some(rest) = text.strip_prefix("\\\\?\\") {
        out.push(rest.to_string());
        out.push(rest.replace('\\', "/"));
    } else if let Some(rest) = text.strip_prefix("//?/") {
        out.push(rest.to_string());
        out.push(rest.replace('/', "\\"));
    }
    let bytes = text.as_bytes();
    if bytes.len() >= 2 && bytes[0].is_ascii_alphabetic() && bytes[1] == b':' {
        let drive = bytes[0].to_ascii_uppercase();
        let lower = bytes[0].to_ascii_lowercase();
        let mut lower_s = String::from_utf8_lossy(&[lower]).into_owned();
        lower_s.push_str(&text[1..]);
        let mut upper_s = String::from_utf8_lossy(&[drive]).into_owned();
        upper_s.push_str(&text[1..]);
        for s in [upper_s, lower_s] {
            out.push(s.clone());
            out.push(s.replace('\\', "/"));
        }
        // Extended drive form: `\\?\C:\...` and its forward-slash spelling.
        let ext = format!("\\\\?\\{}", text.replace('/', "\\"));
        out.push(ext.clone());
        out.push(ext.replace('\\', "/"));
        if let Some(unc) = text.strip_prefix("\\\\?\\UNC\\") {
            out.push(format!("\\\\{}", unc));
        }
    } else if let Some(unc) = text.strip_prefix("\\\\?\\UNC\\") {
        out.push(format!("\\\\{}", unc));
    }
    out.sort();
    out.dedup();
    out
}

/// Expand an actual root into its exact, lexical, canonical and Windows-specific spellings.
fn spellings(path: &Path) -> Result<Vec<String>, String> {
    let mut out = vec![path.to_string_lossy().into_owned()];
    if let Ok(a) = absolute(path) {
        out.push(a.to_string_lossy().into_owned());
    }
    if let Ok(c) = path.canonicalize() {
        out.push(c.to_string_lossy().into_owned());
    }
    let mut all = Vec::new();
    for s in out {
        for v in windows_variants(&s) {
            all.push(v);
        }
    }
    all.sort();
    all.dedup();
    Ok(all)
}

/// Add one private root with its fixed virtual destination; malformed roots are hard errors.
fn add_root(out: &mut Vec<Root>, path: &Path, category: &'static str, to: &'static str) -> Result<(), String> {
    for s in spellings(path)? {
        bad_root(&s)?;
        out.push(Root { spelling: s, category, to });
    }
    Ok(())
}

/// Compute the in-memory private root list for this build. `copy` is the product Cargo
/// subprocess's cwd; `work`, `target`, `kit`, `source` and `out` are the actual paths used.
#[allow(clippy::too_many_arguments)]
pub fn roots(copy: &Path, work: &Path, target: &Path, kit: &Path, source: &Path, out: &Path) -> Result<Vec<Root>, String> {
    let mut out_roots = Vec::new();
    let home = std::env::var_os("CARGO_HOME")
        .map(|v| {
            let p = PathBuf::from(v);
            if p.is_absolute() { p } else { copy.join(p) }
        })
        .or_else(|| home_dir().map(|h| h.join(".cargo")))
        .ok_or("cannot determine the Cargo home")?;
    let home = absolute(&home)?;
    add_root(&mut out_roots, &home, "cargo-home", "/pc/cargo")?;

    let sysroot = rustc_sysroot(copy)?;
    add_root(&mut out_roots, &sysroot, "sysroot", "/pc/sys")?;
    for (p, category, to) in [
        (work, "work", "/pc/work"),
        (copy, "copy", "/pc/src"),
        (target, "target", "/pc/build"),
        (kit, "kit", "/pc/src"),
        (source, "source", "/pc/src"),
        (out, "out", "/pc/src"),
        (&home, "cargo-home", "/pc/cargo"),
    ] {
        add_root(&mut out_roots, p, category, to)?;
    }
    for (var, category) in [("TEMP", "temp"), ("TMP", "temp"), ("TMPDIR", "temp"), ("USERPROFILE", "home"), ("HOME", "home")] {
        if let Some(v) = std::env::var_os(var) {
            let p = PathBuf::from(v);
            if p.is_absolute() && p.exists() {
                add_root(&mut out_roots, &p, category, "/pc/work")?;
            }
        }
    }
    if let Some(h) = home_dir() {
        add_root(&mut out_roots, &h, "home", "/pc/work")?;
    }
    if let Some(t) = std::env::var_os("CARGO_TARGET_DIR") {
        let p = PathBuf::from(t);
        if p.is_absolute() && p.exists() {
            add_root(&mut out_roots, &p, "target", "/pc/build")?;
        }
    }
    // Deduplicate: same spelling and destination, then sort wide to narrow because rustc
    // applies the last matching remapping. Nested private directories keep their own
    // destination; conflicting destinations for one spelling are a hard error.
    let mut by_spelling: BTreeMap<String, Root> = BTreeMap::new();
    for r in out_roots {
        match by_spelling.get(&r.spelling) {
            Some(old) if old.to != r.to => return Err(format!("private root has conflicting destinations: {}", r.category)),
            Some(_) => {}
            None => {
                by_spelling.insert(r.spelling.clone(), r);
            }
        }
    }
    let mut list: Vec<Root> = by_spelling.into_values().collect();
    list.sort_by(|a, b| {
        let d = fold(&a.spelling).len().cmp(&fold(&b.spelling).len());
        d.then_with(|| a.spelling.cmp(&b.spelling))
    });
    Ok(list)
}

fn home_dir() -> Option<PathBuf> {
    std::env::var_os("USERPROFILE").or_else(|| std::env::var_os("HOME")).map(PathBuf::from)
}

fn rustc_sysroot(copy: &Path) -> Result<PathBuf, String> {
    let out = Command::new("rustc").current_dir(copy).args(["--print", "sysroot"]).output().map_err(|_| "rustc --print sysroot failed to spawn".to_string())?;
    if !out.status.success() {
        return Err("rustc --print sysroot failed".into());
    }
    let text = String::from_utf8(out.stdout).map_err(|_| "rustc sysroot is not UTF-8".to_string())?;
    let p = PathBuf::from(text.trim());
    if !p.is_absolute() || !p.is_dir() {
        return Err("rustc sysroot is not an absolute directory".into());
    }
    absolute(&p)
}

/// One-line TOML `--config` assignment with a target-cfg-independent array. Each remap is a
/// separately encoded string, so spaces, Unicode and equal signs inside a root stay intact.
pub fn config_argument(roots: &[Root]) -> Result<String, String> {
    let mut flags = Vec::new();
    for r in roots {
        let flag = format!("--remap-path-prefix={}={}", r.spelling, r.to);
        bad_root(&r.spelling)?;
        flags.push(Toml::String(flag));
    }
    let key = "target.'cfg(all(target_arch = \"wasm32\", target_os = \"unknown\"))'.rustflags";
    let encoded = Toml::Array(flags).to_string();
    Ok(format!("{key}={encoded}"))
}

/// Byte-identical, audited `.cargo/config.toml` in the private copy. Both recipe families
/// record the same front-image hash. The file's `[alias]` and MSVC target flags do not
/// participate in `cargo rustc`'s WASM flags; allowing it is limited to the one path whose
/// exact bytes were already verified by `source::adapt` against the selected recipe.
const AUDITED_COPY_CONFIG: &str = ".cargo/config.toml";
const AUDITED_CONFIG_SHA256: &str = "77ed544f1a042c729cf9a8d9160f39741c590d2820762f3189e7d43e6786bb1c";

fn audited_copy_config(path: &Path, copy: &Path) -> bool {
    if !path.is_file() || absolute(&copy.join(AUDITED_COPY_CONFIG)).ok().as_deref() != absolute(path).ok().as_deref() {
        return false;
    }
    read(path).is_ok_and(|data| crate::support::digest(&data) == AUDITED_CONFIG_SHA256)
}

/// Keys that would change flags, the compiler, wrappers or where intermediate files go.
const DANGEROUS_KEYS: &[&str] = &[
    "build.rustflags",
    "build.rustc",
    "build.rustc-wrapper",
    "build.rustc-workspace-wrapper",
    "build.build-dir",
    "build.target-dir",
    "rustc",
    "rustc-wrapper",
    "rustc-workspace-wrapper",
    "target",
    "target-dir",
];

/// Fixed, bounded category for a dangerous config key. Never returns the key itself: TOML
/// table names (alias names, target cfg strings) are arbitrary external text.
fn dangerous_category(key: &str) -> Option<&'static str> {
    let k = key.to_ascii_lowercase();
    if DANGEROUS_KEYS.contains(&k.as_str()) {
        return Some(match k.as_str() {
            "build.rustflags" | "rustc" => "rustflags",
            "build.rustc" | "build.rustc-wrapper" | "build.rustc-workspace-wrapper" | "rustc-workspace-wrapper" => "compiler",
            "build.build-dir" | "build.target-dir" | "target-dir" => "build-dir",
            "target" => "target",
            _ => "audited-flags",
        });
    }
    if k.starts_with("target.") && (k.ends_with(".rustflags") || k.ends_with(".linker") || k.ends_with(".runner") || k.ends_with(".rustc-wrapper")) {
        return Some("target");
    }
    if k.starts_with("build.rustflags.") {
        return Some("rustflags");
    }
    None
}

fn dangerous_key(key: &str) -> bool {
    dangerous_category(key).is_some()
}

/// Collect TOML table keys recursively, including target-cfg tables and `[build]` entries.
fn keys_of(v: &Toml, prefix: &str, out: &mut BTreeSet<String>) {
    match v {
        Toml::Table(t) => {
            for (k, child) in t {
                let key = if prefix.is_empty() { k.clone() } else { format!("{prefix}.{k}") };
                out.insert(key.clone());
                keys_of(child, &key, out);
            }
        }
        Toml::Array(a) => {
            for child in a {
                keys_of(child, prefix, out);
            }
        }
        _ => {}
    }
}

/// Walk a Cargo config file and its `include` chain. A parse failure, an unsafe include, a
/// key that could override the audited flags or an external remap is a static preflight
/// category; the parser's own text and config contents are never returned.
pub fn config_preflight(path: &Path, seen: &mut BTreeSet<PathBuf>, _env_blocked: &mut bool, copy: &Path) -> Result<(), String> {
    let p = absolute(path)?;
    if !seen.insert(p.clone()) {
        return Ok(());
    }
    let data = read(&p).map_err(|_| "product Cargo config could not be read safely".to_string())?;
    let text = String::from_utf8(data).map_err(|_| "product Cargo config is not UTF-8".to_string())?;
    let v: Toml = toml::from_str(&text).map_err(|_| "product Cargo config could not be parsed safely".to_string())?;
    let mut keys = BTreeSet::new();
    keys_of(&v, "", &mut keys);
    let audited = audited_copy_config(&p, copy);
    for key in &keys {
        if let Some(category) = dangerous_category(key)
            && !audited
        {
            return Err(format!("product Cargo config changes audited flags: {category}"));
        }
    }
    for value in collect_values(&v) {
        if let Some(s) = value.as_str()
            && s.contains("--remap-path-prefix")
        {
            return Err("product Cargo config supplies an external remap".into());
        }
    }
    let include = v.get("include");
    if let Some(inc) = include {
        match inc {
            Toml::String(_) => return Err("product Cargo config include is not a safe array".into()),
            Toml::Array(items) => {
                for item in items {
                    let Some(s) = item.as_str() else {
                        return Err("product Cargo config include is not a string".into());
                    };
                    if Path::new(s).components().any(|c| c == std::path::Component::ParentDir) || Path::new(s).is_symlink() {
                        return Err("product Cargo config include escapes its parent".into());
                    }
                    let child = PathBuf::from(s);
                    let child = if child.is_absolute() { child } else { p.parent().unwrap_or(Path::new(".")).join(child) };
                    let Ok(child) = absolute(&child) else {
                        return Err("product Cargo config include escapes its parent".into());
                    };
                    if !child.starts_with(p.parent().unwrap_or(Path::new("."))) {
                        return Err("product Cargo config include escapes its parent".into());
                    }
                    if child.is_symlink() {
                        return Err("product Cargo config include is not a regular file".into());
                    }
                    config_preflight(&child, seen, _env_blocked, copy)?;
                }
            }
            _ => return Err("product Cargo config include has an unsafe type".into()),
        }
    }
    Ok(())
}

fn collect_values(v: &Toml) -> Vec<&Toml> {
    let mut out = Vec::new();
    match v {
        Toml::Table(t) => {
            for child in t.values() {
                out.extend(collect_values(child));
            }
        }
        Toml::Array(a) => {
            for child in a {
                out.extend(collect_values(child));
            }
        }
        _ => out.push(v),
    }
    out
}

/// Build-only environment preflight: refuse unaudited override layers before Cargo starts.
pub fn environment_preflight() -> Result<(), String> {
    for var in [
        "CARGO_BUILD_RUSTFLAGS",
        "CARGO_BUILD_BUILD_DIR",
        "CARGO_BUILD_RUSTC",
        "CARGO_BUILD_RUSTC_WRAPPER",
        "CARGO_BUILD_RUSTC_WORKSPACE_WRAPPER",
        "CARGO_BUILD_TARGET_DIR",
    ] {
        if std::env::var_os(var).is_some() {
            return Err(format!("{var} must not be set: it can override the isolated product build"));
        }
    }
    Ok(())
}

/// Check the private copy's ancestors and effective Cargo home for configs that could
/// change flags, wrappers, the compiler or the intermediate build directory.
pub fn parent_configs(copy: &Path, cargo_home: &Path) -> Result<(), String> {
    let mut seen = BTreeSet::new();
    let mut blocked = false;
    let mut dir = Some(copy);
    while let Some(d) = dir {
        for name in ["config", "config.toml"] {
            let p = d.join(".cargo").join(name);
            if p.is_file() {
                config_preflight(&p, &mut seen, &mut blocked, copy)?;
                break; // Cargo prefers `config` over `config.toml`.
            }
        }
        dir = d.parent();
    }
    for name in ["config", "config.toml"] {
        let p = cargo_home.join(name);
        if p.is_file() {
            config_preflight(&p, &mut seen, &mut blocked, copy)?;
            break;
        }
    }
    Ok(())
}

/// A root match in one delivery member: only fixed categories and counts, never bytes.
#[derive(Debug)]
pub struct Hit {
    pub member: &'static str,
    pub category: &'static str,
    pub count: usize,
}

/// All known encodings of a root spelling that the scan checks, including unaligned
/// UTF-16 LE/BE and JSON escape spellings. A bounded window keeps the scan linear.
fn encodings(spelling: &str) -> Vec<Vec<u8>> {
    let mut variants = vec![spelling.to_string(), spelling.replace('/', "\\\\"), spelling.replace('\\', "\\\\"), spelling.replace('\\', "/")];
    let json = serde_json::to_string(spelling).unwrap_or_default();
    if json.len() >= 2 {
        variants.push(json[1..json.len() - 1].to_string());
    }
    variants.push(spelling.replace('/', "\\u002f"));
    variants.push(spelling.chars().map(|c| if c.is_ascii() { format!("\\u{:04x}", c as u32) } else { c.to_string() }).collect());
    let mut out = Vec::new();
    for s in variants {
        out.push(s.as_bytes().to_vec());
        let mut le = Vec::with_capacity(s.len() * 2);
        let mut be = Vec::with_capacity(s.len() * 2);
        for c in s.encode_utf16() {
            le.extend_from_slice(&c.to_le_bytes());
            be.extend_from_slice(&c.to_be_bytes());
        }
        out.push(le);
        out.push(be);
    }
    out.sort();
    out.dedup();
    out
}

/// Normalize one candidate haystack for component-boundary comparison while preserving
/// Unicode; only ASCII case and Windows separators are folded.
fn normalized(data: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(data.len());
    for &b in data {
        let b = if b == b'\\' { b'/' } else { b.to_ascii_lowercase() };
        if b == b'/' && out.last() == Some(&b'/') {
            continue;
        }
        out.push(b);
    }
    out
}

/// Normalized spelling used for scanning: a trailing separator is not part of the root's
/// component sequence, and a bare directory root must never fold to an empty needle.
fn scan_spelling(spelling: &str) -> String {
    let folded = fold(spelling);
    if folded.is_empty() { spelling.to_string() } else { folded }
}

/// A byte immediately after a root spelling continues its last component when it is
/// alphanumeric or ordinary filename punctuation: `R2/x`, `R_copy/x`, `R-copy/x` and
/// `R.copy/x` are sibling names, not private-path leaks. A separator, quote, escape,
/// control byte or arbitrary binary metadata ends the component instead. Ambiguous binary
/// bytes therefore keep the conservative hit decision, while ordinary sibling names do not
/// become false positives.
fn continues_root_component(b: u8) -> bool {
    b.is_ascii_alphanumeric()
        || matches!(
            b,
            b'_' | b'-' | b'.' | b'+' | b'@' | b'~' | b'%' | b'$' | b'#' | b',' | b';' | b'&' | b'!' | b'(' | b')' | b'[' | b']' | b'{' | b'}' | b'=' | b'^'
        )
}

/// Count private-root needles in arbitrary binary bytes. A root is an absolute component
/// sequence, so its start is a component boundary regardless of the preceding byte: a WASM
/// LEB128 length byte, an arbitrary ASCII letter/digit or a non-UTF-8 byte immediately
/// before a complete root must not veto the match. Only a byte continuing the last root
/// component vetoes it, so sibling names (`<root>2/x`, `<root>_copy/x`) stay clean; a
/// separator, quote, control byte, escape or end of data after the root is a real
/// child/encoding. An empty needle set, empty haystack, shorter/equal-length haystack and
/// the last possible start are all bounded by the shortest non-empty needle.
fn scan_needles(hay: &[u8], needles: &[(Vec<u8>, &'static str)], counts: &mut BTreeMap<&'static str, usize>) {
    let Some(min) = needles.iter().filter(|(n, _)| !n.is_empty()).map(|(n, _)| n.len()).min() else {
        return;
    };
    let mut by_first: BTreeMap<u8, Vec<usize>> = BTreeMap::new();
    for (i, (n, _)) in needles.iter().enumerate() {
        if !n.is_empty() {
            by_first.entry(n[0]).or_default().push(i);
        }
    }
    if hay.len() < min {
        return;
    }
    for i in 0..=hay.len() - min {
        let Some(candidates) = by_first.get(&hay[i]) else {
            continue;
        };
        for &j in candidates {
            let (n, category) = &needles[j];
            let Some(end) = i.checked_add(n.len()).filter(|end| *end <= hay.len()) else {
                continue;
            };
            if &hay[i..end] == n.as_slice() && (end == hay.len() || !continues_root_component(hay[end])) {
                *counts.entry(category).or_default() += 1;
            }
        }
    }
}

/// Count a fixed relative generic marker. Unlike an absolute root, its preceding and
/// following ASCII alphanumerics are ordinary word characters and do not form a path.
fn count_occurrences(haystack: &[u8], needle: &[u8]) -> usize {
    if needle.is_empty() || needle.len() > haystack.len() {
        return 0;
    }
    let mut n = 0;
    for i in 0..=haystack.len() - needle.len() {
        if &haystack[i..i + needle.len()] == needle
            && (i == 0 || !haystack[i - 1].is_ascii_alphanumeric())
            && (i + needle.len() == haystack.len()
                || !haystack[i + needle.len()].is_ascii_alphanumeric()
                || haystack[i + needle.len()] == b'/'
                || haystack[i + needle.len()] == b'\\'
                || haystack[i + needle.len()] == b'"')
        {
            n += 1;
        }
    }
    n
}

/// Scan all bytes of one delivery member and return only safe hit categories/counts.
fn member_hits(member: &'static str, data: &[u8], roots: &[Root], parse_json: bool, extra: bool) -> Vec<Hit> {
    let mut counts: BTreeMap<&'static str, usize> = BTreeMap::new();
    let hay = normalized(data);
    let mut enc_cache: BTreeMap<String, Vec<Vec<u8>>> = BTreeMap::new();
    let mut needles: Vec<(Vec<u8>, &'static str)> = Vec::new();
    for r in roots {
        let spelling = scan_spelling(&r.spelling);
        let encs = enc_cache.entry(spelling.clone()).or_insert_with(|| encodings(&spelling));
        for e in encs {
            needles.push((normalized(e), r.category));
        }
    }
    needles.sort();
    needles.dedup();
    scan_needles(&hay, &needles, &mut counts);
    if parse_json && let Ok(v) = serde_json::from_slice::<Value>(data) {
        for s in json_strings(&v) {
            let f = fold(&s);
            for r in roots {
                if component_prefix(&f, &fold(&r.spelling)) {
                    *counts.entry(r.category).or_default() += 1;
                }
            }
        }
    }
    if extra {
        // Fixed virtual destinations and ordinary relative suffixes are not leaks.
        for marker in ["file:///", "CARGO_MANIFEST_DIR", "registry/src", "git/checkouts", "rustlib/src/rust/library"] {
            let n = count_occurrences(&hay, marker.to_ascii_lowercase().as_bytes());
            if n > 0 {
                for r in roots {
                    if component_prefix(&fold(&r.spelling), marker) || fold(&r.spelling).contains(marker) {
                        *counts.entry(r.category).or_default() += n;
                        break;
                    }
                }
            }
        }
    }
    counts.into_iter().map(|(category, count)| Hit { member, category, count }).collect()
}

fn json_strings(v: &Value) -> Vec<String> {
    let mut out = Vec::new();
    match v {
        Value::String(s) => out.push(s.clone()),
        Value::Array(a) => {
            for x in a {
                out.extend(json_strings(x));
            }
        }
        Value::Object(o) => {
            for (k, x) in o {
                out.push(k.clone());
                out.extend(json_strings(x));
            }
        }
        _ => {}
    }
    out
}

/// Classify a delivery member from its exact package-relative name.
fn member_class(name: &str) -> (&'static str, bool, bool) {
    match name.rsplit('/').next().unwrap_or(name) {
        "ag-psd-photocraft_bg.wasm" => ("wasm", false, false),
        "ag-psd-photocraft.js" | "ag-psd-photocraft.d.ts" | "ag-psd-photocraft_bg.wasm.d.ts" => ("script", false, true),
        "manifest.json" => ("manifest", true, true),
        "README.md" => ("readme", false, true),
        "SHA256SUMS" => ("sums", false, false),
        "photocraft-lite.mjs" | "photocraft-lite.cmd" | "photocraft-lite" => ("cli", false, true),
        "package.json" => ("package", true, true),
        "LICENSE-MIT" | "LICENSE-APACHE" | "NOTICE" | "ATTRIBUTION.md" => ("notice", false, false),
        _ if name.starts_with("licenses/") => ("licence", false, false),
        _ => ("other", false, true),
    }
}

/// The required second layer: check the actual 17 package bytes and the exact two
/// serialized external buffers before any external directory is created or written.
/// Errors contain only the phase, member category and root category/count.
pub fn delivery_gate(files: &BTreeMap<String, Vec<u8>>, sidecar: &[u8], report: &[u8], roots: &[Root]) -> Result<(), String> {
    if files.len() != 17 {
        return Err("delivery gate: unexpected package file count".into());
    }
    let mut all: Vec<(&'static str, bool, bool, &[u8])> = files
        .iter()
        .map(|(name, data)| {
            let (m, j, e) = member_class(name);
            (m, j, e, data.as_slice())
        })
        .collect();
    all.push(("sidecar", false, false, sidecar));
    all.push(("report", true, true, report));
    for (member, json, extra, data) in all {
        let hits = member_hits(member, data, roots, json, extra);
        if let Some(h) = hits.first() {
            return Err(format!("delivery gate: private path bytes in {} ({} category, {} hit(s))", h.member, h.category, h.count));
        }
    }
    Ok(())
}

/// Self-contained unit regressions for the pure scanner and root helpers.
#[allow(dead_code)]
pub fn self_test() {
    let r = Root { spelling: "C:\\Users\\A B\\root".into(), category: "test-root", to: "/pc/src" };
    let roots = vec![r.clone()];
    assert!(config_argument(&roots).unwrap().contains("--remap-path-prefix=C:\\Users\\A B\\root=/pc/src"));
    assert_eq!(config_argument(&roots).unwrap().matches("--remap-path-prefix").count(), 1);
    let mut _virtual = String::new();
    for to in VIRTUAL {
        assert!(!to.contains('='));
        _virtual.push_str(to);
    }
    assert!(_virtual.starts_with("/pc/"));
    assert!(bad_root("").is_err());
    assert!(bad_root("/tmp/../ambiguous").is_err());
    assert!(config_argument(&[Root { spelling: "C:\\A B=x\\root".into(), category: "test-root", to: "/pc/src" }]).unwrap().contains("C:\\A B=x\\root=/pc/src"));
    assert!(bad_root("relative/path").is_err());
    assert!(fold("C:\\Users\\A//B") == "c:/users/a/b");
    assert!(component_prefix("c:/users/a/b", "c:/users/a"));
    assert!(!component_prefix("c:/users/ab", "c:/users/a"));
    let enc = encodings("C:\\A");
    assert!(enc.contains(&"C:\\A".as_bytes().to_vec()));
    assert!(enc.iter().any(|e| e.windows(2).any(|w| w == b"C\0")));
    let clean = b"ordinary relative path /pc/src/nested and a legal file URI";
    assert!(member_hits("test", clean, &roots, true, true).is_empty());
    for spelling in ["C:\\Users\\A B\\root", "C:/Users/A B/root", "C:\\\\Users\\\\A B\\\\root", "c:\\users\\a b\\root"] {
        let data = format!("prefix {spelling}/generated.rs suffix").into_bytes();
        assert!(!member_hits("test", &data, &roots, false, false).is_empty(), "missed {spelling}");
    }
    let mut utf16le = Vec::new();
    for c in "C:\\Users\\A B\\root".encode_utf16() {
        utf16le.extend_from_slice(&c.to_le_bytes());
    }
    let mut odd = vec![0xab];
    odd.extend_from_slice(&utf16le);
    odd.push(0xcd);
    assert!(!member_hits("test", &odd, &roots, false, false).is_empty(), "missed unaligned UTF-16LE");
    let json = br#"{"generated":"C:\\Users\\A B\\root\\x"}"#;
    assert!(!member_hits("test", json, &roots, true, false).is_empty(), "missed escaped JSON");
    // Sibling component names are not the root or its child, even in binary/JSON bytes.
    // Underscore, dash and dot are ordinary filename punctuation, not separators after R.
    let near_names = [
        "C:/Users/A B/root2/x",
        "C:/Users/A B/rootx/y",
        "x C:/Users/A B/root2/x",
        "C:/Users/A B/root_copy/x",
        "C:/Users/A B/root-copy/x",
        "C:/Users/A B/root.copy/x",
    ];
    for near in near_names {
        for member in ["wasm", "notice", "sidecar", "report"] {
            assert!(member_hits(member, near.as_bytes(), &roots, true, true).is_empty(), "false hit for {member} {near}");
        }
    }
    // An actual private parent of those siblings is still a real hit; the single-root
    // negatives above are a scanner decision, not a licence to ignore an upper root.
    let parent_roots = vec![Root { spelling: "C:/Users/A B".into(), category: "parent-root", to: "/pc/work" }, r.clone()];
    for near in near_names {
        assert!(member_hits("wasm", near.as_bytes(), &parent_roots, true, true).iter().any(|h| h.category == "parent-root"), "missed parent root for {near}");
    }
    // Empty/short buffers and the last possible start are safe at the scanner layer; an
    // empty root set scans nothing, and other delivery contracts stay in delivery_gate.
    let spelling = scan_spelling(&r.spelling);
    let shortest = encodings(&spelling).iter().map(|e| normalized(e).len()).min().unwrap();
    for data in [&b""[..], b"c", b"c:/", &vec![b'x'; shortest - 1][..], &vec![b'x'; shortest][..], &vec![b'c'; shortest][..]] {
        assert!(member_hits("wasm", data, &roots, false, false).is_empty(), "scanner unsafe for {} bytes", data.len());
    }
    assert!(member_hits("wasm", b"short buffer", &[], false, false).is_empty());
    let mut last_start = vec![b'x'; shortest - 1];
    last_start.extend_from_slice(spelling.as_bytes());
    assert!(!member_hits("wasm", &last_start, &roots, false, false).is_empty(), "missed root at the last start");
    // Real R followed by a separator, end of data, quote, control byte or binary metadata
    // is still a hit; only a byte continuing the final component is excluded.
    for suffix in [b"/x.rs" as &[u8], b"\\x.rs", b"\"", b"\0", b"\x01", b"\xef"] {
        let mut data = b"C:/Users/A B/root".to_vec();
        data.extend_from_slice(suffix);
        assert!(!member_hits("wasm", &data, &roots, false, false).is_empty(), "missed root before {suffix:?}");
    }
    // A WASM length byte or arbitrary alphanumeric byte immediately before a complete root
    // is binary metadata, not a path component; the root must still be found.
    for prefix in *b"9AL" {
        let mut data = vec![0xab, prefix];
        data.extend_from_slice(b"C:/Users/A B/root/x.rs");
        data.push(0xef);
        assert!(!member_hits("test", &data, &roots, false, false).is_empty(), "missed binary root after {prefix}");
    }
    let tail = vec![
        Root { spelling: "C:/Users/A B/root/".into(), category: "test-root", to: "/pc/src" },
        Root { spelling: "C:/Users/A B/root\\".into(), category: "test-root", to: "/pc/src" },
    ];
    for child in ["generated.rs", "src/main.rs"] {
        let data = format!("C:/Users/A B/root/{child}").into_bytes();
        assert!(!member_hits("test", &data, &tail, false, false).is_empty(), "missed trailing-separator root child {child}");
    }
    let escaped = "C:/Users/A B/root/".chars().map(|c| format!("\\u{:04x}", c as u32)).collect::<String>();
    let data = format!("{{\"a\":\"{escaped}generated.rs\"}}").into_bytes();
    assert!(!member_hits("test", &data, &tail, true, false).is_empty(), "missed escaped trailing-separator root");
    let args = config_argument(&roots).unwrap();
    assert!(args.starts_with("target.'cfg(all(target_arch = \"wasm32\", target_os = \"unknown\"))'.rustflags="));
    assert!(args.ends_with("]"));
    assert!(!args.contains('\n'));
    assert!(dangerous_key("build.rustflags"));
    assert!(dangerous_key("target.'cfg(...)'.rustflags"));
    assert!(dangerous_key("build.build-dir"));
    assert!(!dangerous_key("net.offline"));
    assert!(!dangerous_key("registries.crates-io.protocol"));
}

/// Pure regression helpers for hostile configuration and safe-log samples; called by it/main.rs.
#[allow(dead_code)]
pub fn preflight_self_test(dir: &std::path::Path) {
    let cfg = dir.join(".cargo/config.toml");
    fs_create(&cfg, b"[net]\noffline = true\n");
    let mut seen = std::collections::BTreeSet::new();
    let mut blocked = false;
    let copy = dir.join("copy");
    assert!(config_preflight(&cfg, &mut seen, &mut blocked, &copy).is_ok());
    assert!(!blocked);
    fs_create(&cfg, b"[build]\nrustflags = [\"--cfg x\"]\n");
    assert!(config_preflight(&cfg, &mut std::collections::BTreeSet::new(), &mut blocked, &copy).unwrap_err().contains("audited flags"));
    fs_create(&cfg, b"include = \"other.toml\"\n");
    assert!(config_preflight(&cfg, &mut std::collections::BTreeSet::new(), &mut blocked, &copy).unwrap_err().contains("include"));
    fs_create(&cfg, b"[build]\nbuild-dir = \"/tmp/x\"\n");
    assert!(config_preflight(&cfg, &mut std::collections::BTreeSet::new(), &mut blocked, &copy).unwrap_err().contains("audited flags"));
    // The one audited private-copy config is allowed by exact path and exact bytes; arbitrary
    // table names, values, parse failures and diagnostics never appear in an error.
    fs_create(&dir.join("copy/.cargo/config.toml"), include_bytes!("../binding/cargo-config.toml"));
    assert!(config_preflight(&dir.join("copy/.cargo/config.toml"), &mut std::collections::BTreeSet::new(), &mut blocked, &copy).is_ok());
    for (label, bytes) in [
        ("hostile-key", b"[alias.\"PSEUDO-PRIVATE-ROOT\"]\nx = \"run\"\n".as_slice()),
        ("hostile-value", b"[alias]\nx = \"PSEUDO-PRIVATE-ROOT\"\n".as_slice()),
        ("parse", b"[PSEUDO-PRIVATE-ROOT\n".as_slice()),
    ] {
        fs_create(&dir.join("copy/.cargo/config.toml"), bytes);
        let r = config_preflight(&dir.join("copy/.cargo/config.toml"), &mut std::collections::BTreeSet::new(), &mut blocked, &copy);
        // A pseudo-private token in a non-dangerous key or value is ordinary config data;
        // only a dangerous key or a parse failure produces a fixed-category refusal.
        if let Err(e) = r {
            assert!(!e.contains("PSEUDO-PRIVATE-ROOT"), "{label} echoed config text: {e}");
        }
    }
    fs_create(&cfg, b"[target.'cfg(PSEUDO-PRIVATE-ROOT)']\nrustflags = []\n");
    let e = config_preflight(&cfg, &mut std::collections::BTreeSet::new(), &mut blocked, &copy).unwrap_err();
    assert!(!e.contains("PSEUDO-PRIVATE-ROOT") && e.contains("audited flags"));
    let roots = vec![Root { spelling: "C:\\Host\\Private".into(), category: "host-root", to: "/pc/src" }];
    let mut files = std::collections::BTreeMap::new();
    for i in 0..17 {
        files.insert(format!("photocraft-lite-0.24.6/f{i}"), b"ordinary text /pc/src/rel".to_vec());
    }
    assert!(delivery_gate(&files, b"hash  photocraft-lite-0.24.6.zip\n", b"{}", &roots).is_ok());
    files.insert("photocraft-lite-0.24.6/f3".into(), b"C:\\Host\\Private\\generated.rs".to_vec());
    let e = delivery_gate(&files, b"hash  photocraft-lite-0.24.6.zip\n", b"{}", &roots).unwrap_err();
    assert!(e.contains("delivery gate") && e.contains("host-root"));
    assert!(!e.contains("Host") && !e.contains("Private"));
    files.insert("photocraft-lite-0.24.6/f3".into(), br#"{"x":"C:\\Host\\Private\\x"}"#.to_vec());
    let e = delivery_gate(&files, b"hash  photocraft-lite-0.24.6.zip\n", b"{}", &roots).unwrap_err();
    assert!(e.contains("delivery gate") && e.contains("host-root"), "{e}");
    assert!(!e.contains("Host") && !e.contains("Private"));
    files.insert("photocraft-lite-0.24.6/f3".into(), b"C:/Host/Private/generated.rs".to_vec());
    let e = delivery_gate(&files, b"hash  photocraft-lite-0.24.6.zip\n", b"{}", &roots).unwrap_err();
    assert!(e.contains("delivery gate") && e.contains("host-root"), "{e}");
    assert!(!e.contains("Host") && !e.contains("Private"));
}

fn fs_create(p: &std::path::Path, data: &[u8]) {
    std::fs::create_dir_all(p.parent().unwrap()).unwrap();
    std::fs::write(p, data).unwrap();
}
