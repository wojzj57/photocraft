//! Shared, side-effect-free helpers: hashes, files, exact commands and tool-string parsing.

use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

use sha2::{Digest, Sha256};

pub fn digest(bytes: &[u8]) -> String {
    let mut h = Sha256::new();
    h.update(bytes);
    hex(&h.finalize())
}

pub fn hex(bytes: &[u8]) -> String {
    let mut s = String::with_capacity(bytes.len() * 2);
    for b in bytes {
        s.push_str(&format!("{b:02x}"));
    }
    s
}

pub fn read(path: &Path) -> Result<Vec<u8>, String> {
    fs::read(path).map_err(|e| format!("read {}: {e}", path.display()))
}

pub fn write(path: &Path, data: &[u8]) -> Result<(), String> {
    fs::write(path, data).map_err(|e| format!("write {}: {e}", path.display()))
}

/// Absolute, lexically normalized path (no symlink resolution: callers check for links).
pub fn absolute(path: &Path) -> Result<PathBuf, String> {
    let base = if path.is_absolute() { PathBuf::new() } else { std::env::current_dir().map_err(|e| format!("current_dir: {e}"))? };
    let joined = base.join(path);
    let mut out = PathBuf::new();
    for c in joined.components() {
        match c {
            std::path::Component::Prefix(p) => out.push(p.as_os_str()),
            std::path::Component::RootDir => out.push(std::path::MAIN_SEPARATOR_STR),
            std::path::Component::CurDir => {}
            std::path::Component::ParentDir => {
                if !out.pop() {
                    return Err(format!("path escapes its root: {}", path.display()));
                }
            }
            std::path::Component::Normal(n) => out.push(n),
        }
    }
    Ok(out)
}

/// Reject links/junctions: `symlink_metadata` reports reparse points on Windows too.
pub fn plain_dir(path: &Path) -> Result<(), String> {
    let m = fs::symlink_metadata(path).map_err(|e| format!("stat {}: {e}", path.display()))?;
    if !m.is_dir() {
        return Err(format!("not a plain directory: {}", path.display()));
    }
    #[cfg(windows)]
    if m.file_type().is_symlink() {
        return Err(format!("directory is a link/junction: {}", path.display()));
    }
    Ok(())
}

/// True when `child` is `parent` or is inside it (lexical, absolute paths).
pub fn inside(child: &Path, parent: &Path) -> bool {
    child == parent || child.starts_with(parent)
}

/// Reject overlapping paths in both directions (including equality).
pub fn overlaps(a: &Path, b: &Path) -> bool {
    inside(a, b) || inside(b, a)
}

pub fn which(name: &str) -> Option<PathBuf> {
    let path = std::env::var_os("PATH")?;
    for dir in std::env::split_paths(&path) {
        for candidate in [dir.join(name), dir.join(format!("{name}.exe"))] {
            if candidate.is_file() {
                return Some(candidate);
            }
        }
    }
    None
}

pub fn exec(cmd: &mut Command, what: &str) -> Result<(), String> {
    eprintln!("$ {what}");
    let status = cmd.stdout(Stdio::null()).stderr(Stdio::null()).status().map_err(|_| format!("{what}: failed to spawn"))?;
    if status.success() { Ok(()) } else { Err(format!("{what}: exited with {status}")) }
}

pub fn output(cmd: &mut Command, what: &str) -> Result<Vec<u8>, String> {
    eprintln!("$ {what}");
    let out = cmd.output().map_err(|_| format!("{what}: failed to spawn"))?;
    if out.status.success() { Ok(out.stdout) } else { Err(format!("{what}: exited with {}", out.status)) }
}

/// A command that pipes bytes to stdin and captures stdout.
/// Writing in a separate thread avoids deadlock when the child's stdout pipe fills
/// while the parent is still writing a large query (for example `cat-file --batch`).
pub fn stdin_output(cmd: &mut Command, data: &[u8], what: &str) -> Result<Vec<u8>, String> {
    use std::io::Write;
    eprintln!("$ {what}");
    let mut child = cmd.stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::piped()).spawn().map_err(|_| format!("{what}: failed to spawn"))?;
    let mut stdin = child.stdin.take().ok_or("no stdin")?;
    let query = data.to_vec();
    let label = what.to_string();
    let writer = std::thread::spawn(move || stdin.write_all(&query).map_err(|e| format!("{label}: stdin: {e}")));
    let out = child.wait_with_output().map_err(|_| format!("{what}: wait failed"))?;
    writer.join().map_err(|_| format!("{what}: stdin writer panicked"))?.map_err(|e| format!("{what}: {e}"))?;
    if out.status.success() { Ok(out.stdout) } else { Err(format!("{what}: exited with {}", out.status)) }
}

/// Content SHA-256 of a directory tree: one `sha256  relative/path\n` line per regular file,
/// UTF-8 byte-sorted paths with forward slashes, then the hash of all concatenated lines.
/// No CRLF conversion, no BOM, no directory entries. Links and special files are errors.
/// One content-hashed regular file: relative path, bytes, hex digest.
pub type FileItem = (String, Vec<u8>, String);
pub type TreeDigest = (usize, u64, String, Vec<FileItem>);

pub fn content_sha(dir: &Path) -> Result<TreeDigest, String> {
    let mut items: Vec<FileItem> = Vec::new();
    fn walk(dir: &Path, rel: &str, out: &mut Vec<FileItem>) -> Result<(), String> {
        let mut names: Vec<_> =
            fs::read_dir(dir).map_err(|e| format!("read_dir {}: {e}", dir.display()))?.map(|e| e.map_err(|e| e.to_string())).collect::<Result<Vec<_>, _>>()?;
        names.sort_by_key(|e| e.file_name());
        for e in names {
            let name = e.file_name();
            let name = name.to_str().ok_or_else(|| format!("non-UTF-8 path in {}", dir.display()))?;
            if name.contains('\\') || name.contains('/') || name == "." || name == ".." {
                return Err(format!("ambiguous path component {name:?}"));
            }
            let r = if rel.is_empty() { name.to_string() } else { format!("{rel}/{name}") };
            let p = dir.join(name);
            let m = fs::symlink_metadata(&p).map_err(|e| format!("stat {}: {e}", p.display()))?;
            if m.is_dir() {
                walk(&p, &r, out)?;
            } else if m.is_file() {
                let data = read(&p)?;
                out.push((r, data.clone(), digest(&data)));
            } else {
                return Err(format!("unsupported special file or link: {r}"));
            }
        }
        Ok(())
    }
    walk(dir, "", &mut items)?;
    items.sort_by(|a, b| a.0.cmp(&b.0));
    // Case-folding collisions would be ambiguous on Windows checkouts.
    for pair in items.windows(2) {
        if pair[0].0.eq_ignore_ascii_case(&pair[1].0) && pair[0].0 != pair[1].0 {
            return Err(format!("case-fold collision: {} vs {}", pair[0].0, pair[1].0));
        }
    }
    let mut lines = String::new();
    let mut bytes = 0u64;
    for (r, data, hash) in &items {
        lines.push_str(hash);
        lines.push_str("  ");
        lines.push_str(r);
        lines.push('\n');
        bytes += data.len() as u64;
    }
    let all = digest(lines.as_bytes());
    Ok((items.len(), bytes, all, items))
}

pub fn json_pretty(v: &serde_json::Value) -> Result<Vec<u8>, String> {
    let mut s = serde_json::to_string_pretty(v).map_err(|e| e.to_string())?.into_bytes();
    s.push(b'\n');
    Ok(s)
}

/// Refuse environment overrides that would change the product build or its identity.
pub fn clean_environment() -> Result<(), String> {
    for var in [
        "PHOTOCRAFT_VERSION",
        "PHOTOCRAFT_BUILD_SHA",
        "PHOTOCRAFT_BUILD_DATE",
        "RUSTFLAGS",
        "CARGO_ENCODED_RUSTFLAGS",
        "CARGO_TARGET_WASM32_UNKNOWN_UNKNOWN_RUSTFLAGS",
        "RUSTC_WRAPPER",
        "RUSTC_WORKSPACE_WRAPPER",
        "CARGO_BUILD_RUSTC_WRAPPER",
        "NODE_OPTIONS",
    ] {
        if std::env::var_os(var).is_some() {
            return Err(format!("{var} must not be set: it can change the isolated product build"));
        }
    }
    for (k, _) in std::env::vars() {
        if k.starts_with("CARGO_PROFILE_LITE_") {
            return Err(format!("{k} must not be set: it overrides the isolated lite profile"));
        }
    }
    Ok(())
}

/// Reject a parent project's `.cargo/config.toml` that would affect the tool's own
/// `--locked` build. The audited source's own `.cargo/config.toml` is expected (it is one
/// of the six front files), so a cwd at that checkout's root is allowed only when the
/// config is byte-identical to the recipe's audited front image; any other parent config
/// still fails. An unrelated host cwd with a custom config is rejected as before.
pub fn clean_host_cargo_config(audited_config: Option<&[u8]>) -> Result<(), String> {
    let mut dir = std::env::current_dir().map_err(|e| format!("current_dir: {e}"))?;
    loop {
        let p = dir.join(".cargo/config.toml");
        if p.exists() {
            let data = read(&p)?;
            if audited_config != Some(data.as_slice()) {
                return Err(format!("parent Cargo configuration would affect the tool build: {}", p.display()));
            }
            return Ok(());
        }
        if !dir.pop() {
            return Ok(());
        }
    }
}

#[derive(Clone, Debug)]
pub struct Tool {
    pub name: &'static str,
    pub path: PathBuf,
    pub version: String,
}

pub fn tool(name: &'static str, version_arg: &[&str], expected: &str, hint: &str) -> Result<Tool, String> {
    let out = Command::new(name).args(version_arg).output().map_err(|_| format!("{name} is required but could not run\ninstall: {hint}"))?;
    let text = format!("{}{}", String::from_utf8_lossy(&out.stdout), String::from_utf8_lossy(&out.stderr));
    if !out.status.success() || !text.contains(expected) {
        return Err(format!("{name} version mismatch\ninstall: {hint}"));
    }
    let path = which(name).ok_or_else(|| format!("{name} not found on PATH\ninstall: {hint}"))?;
    Ok(Tool { name, path, version: text.trim().lines().next().unwrap_or("").to_string() })
}

/// Turn tool versions into a JSON object.
pub fn tools_value(tools: &[Tool]) -> serde_json::Value {
    serde_json::Value::Object(tools.iter().map(|t| (t.name.to_string(), serde_json::Value::String(t.version.clone()))).collect())
}

/// Explicit, small upper bound on system-entropy attempts; a test asserts its value.
pub const WORK_ATTEMPTS: usize = 8;

/// The private work area's name has a platform-dependent fixed prefix. A local single-variable
/// fixture with this MSVC linker measured LNK1104 for a readable input library at an
/// unprefixed absolute path of 260 characters or more; the shorter Windows prefix keeps the
/// audited deep `target/lite/build/...` paths below that measured boundary. This is not a
/// guarantee about arbitrary hosts or prefix lengths. Other platforms keep the original
/// descriptive spelling; the 16-byte system-random hex suffix is unchanged everywhere.
#[cfg(windows)]
pub fn work_prefix(bytes: &[u8; 16]) -> String {
    format!(".pc-{}", hex(bytes))
}

#[cfg(not(windows))]
pub fn work_prefix(bytes: &[u8; 16]) -> String {
    format!(".photocraft-lite-work-{}-", hex(bytes))
}

/// Returns the created `TempDir` and the exact prefix of every creation attempt, so tests
/// can check fresh entropy, exclusive creation and the bounded number of attempts. A tuple
/// keeps the prefix history usable without a binary-only dead field.
///
/// Create the private work area with a fresh 16-byte system-random prefix on each attempt.
/// `Builder::rand_bytes(0)` makes each Builder call exactly one exclusive `create_dir`, so
/// the total number of attempts is exactly `WORK_ATTEMPTS`; collisions are the only retried
/// error, and each retry takes new entropy. Entropy failure, exhaustion and other IO errors
/// are hard failures: the caller's system-temp fallback covers only `fallback: true`.
pub fn private_work_area(parent: &Path, mut entropy: impl FnMut(&mut [u8]) -> Result<(), String>) -> Result<(tempfile::TempDir, Vec<String>), (String, bool)> {
    let mut prefixes = Vec::new();
    let mut last = None;
    for _ in 0..WORK_ATTEMPTS {
        let mut bytes = [0u8; 16];
        entropy(&mut bytes).map_err(|e| (format!("private work area system entropy failed: {e}"), false))?;
        let prefix = work_prefix(&bytes);
        prefixes.push(prefix.clone());
        match tempfile::Builder::new().prefix(&prefix).rand_bytes(0).tempdir_in(parent) {
            Ok(dir) => return Ok((dir, prefixes)),
            Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => last = Some(e),
            Err(e) => return Err((format!("create private work area: {e}"), true)),
        }
    }
    Err((format!("private work area exhausted {WORK_ATTEMPTS} system-random attempts: {}", last.map(|e| e.to_string()).unwrap_or_default()), false))
}
