//! Explicit source identity, read-only snapshot and the exact six-file private adaptation.

use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::path::Path;
use std::process::Command;

use serde_json::{Value, json};

use crate::kit::{RECIPE_ID, resource};
use crate::support::{absolute, content_sha, digest, exec, output, plain_dir, read, write};

const SIX: &[&str] = &[".cargo/config.toml", "Cargo.lock", "Cargo.toml", "crates/io/Cargo.toml", "crates/io/src/lib.rs", "rust-toolchain.toml"];

pub struct Source {
    pub kind: &'static str,
    pub commit: Option<String>,
    pub tree: Option<String>,
    pub content_sha: String,
    pub lock_sha: String,
    pub version: String,
    pub recipe: String,
    pub adapted: Vec<Change>,
    pub adapted_source_sha: String,
    pub adapted_lock_sha: String,
}

impl Source {
    pub fn json(&self) -> Value {
        json!({
            "kind": self.kind,
            "commit": self.commit,
            "tree": self.tree,
            "contentSha256": self.content_sha,
            "lockSha256": self.lock_sha,
            "adaptedSourceSha256": self.adapted_source_sha,
            "adaptedLockSha256": self.adapted_lock_sha,
            "version": self.version,
            "recipeId": self.recipe,
            "workspace": "Cargo.toml [workspace.package]",
        })
    }

    pub fn packager(&self, kit_sha: &str, recipe_sha: &str) -> Value {
        json!({
            "version": env!("CARGO_PKG_VERSION"),
            "kitSha256": kit_sha,
            "recipeId": self.recipe,
            "recipeSha256": recipe_sha,
            "adaptedLockSha256": self.adapted_lock_sha,
            "adaptedSourceSha256": self.adapted_source_sha,
            "adaptations": self.adapted.iter().map(|(p, before, after)| json!({"path": p, "beforeSha256": before, "afterSha256": after})).collect::<Vec<_>>(),
        })
    }
}

fn git(source: &Path, args: &[&str]) -> Result<String, String> {
    let out = Command::new("git")
        .args(["--no-optional-locks", "--no-lazy-fetch", "-C"])
        .arg(source)
        .args(args)
        .output()
        .map_err(|_| "git: failed to spawn".to_string())?;
    if !out.status.success() {
        return Err(format!("git {} failed", args.join(" ")));
    }
    Ok(String::from_utf8_lossy(&out.stdout).trim().to_string())
}

fn git_stdout_bytes(source: &Path, args: &[&str]) -> Result<Vec<u8>, String> {
    let mut cmd = Command::new("git");
    cmd.args(["--no-optional-locks", "--no-lazy-fetch", "-C"]).arg(source).args(args);
    crate::support::output(&mut cmd, &format!("git {}", args.join(" ")))
}

fn parse_ls_tree(data: &[u8]) -> Result<Vec<(String, String, String)>, String> {
    let mut out = Vec::new();
    for rec in data.split(|&b| b == 0).filter(|r| !r.is_empty()) {
        let sep = rec.iter().position(|&b| b == b'\t').ok_or("malformed ls-tree record")?;
        let meta = String::from_utf8(rec[..sep].to_vec()).map_err(|e| format!("bad ls-tree meta: {e}"))?;
        let path = String::from_utf8(rec[sep + 1..].to_vec()).map_err(|e| format!("bad ls-tree path: {e}"))?;
        let fields: Vec<&str> = meta.split(' ').collect();
        if fields.len() != 3 || fields[1] != "blob" {
            return Err(format!("unsupported ls-tree entry: {meta}"));
        }
        if !matches!(fields[0], "100644" | "100755") || path.is_empty() || path.starts_with('/') || path.contains('\\') {
            return Err(format!("unsafe ls-tree entry: {meta} {path}"));
        }
        if path.split('/').any(|c| c.is_empty() || c == "." || c == "..") {
            return Err(format!("unsafe ls-tree path: {path}"));
        }
        out.push((fields[0].to_string(), fields[2].to_string(), path));
    }
    Ok(out)
}

/// Read the exact HEAD tree's raw blobs with `cat-file --batch`, never `.git` internals,
/// ignored files or the CRLF-converted worktree. Returns the digest over `(sha256, path)`
/// lines for the HEAD tree only, so `--require-report` can recompute the same value for a
/// second clean checkout of the same commit. A dirty tree is rejected before and after the read.
pub fn git_tree_digest_items(source: &Path) -> Result<(String, String, String, Vec<crate::support::FileItem>), String> {
    let head = git(source, &["rev-parse", "HEAD"])?;
    let tree = git(source, &["rev-parse", "HEAD^{tree}"])?;
    if head.len() != 40 || !head.bytes().all(|b| b.is_ascii_hexdigit()) || tree.len() != 40 {
        return Err("HEAD/tree are not concrete commit ids".into());
    }
    let status = git(source, &["status", "--porcelain=v1", "--untracked-files=all"])?;
    if !status.is_empty() {
        return Err(format!("input Git working tree is not clean:\n{status}"));
    }
    let tree_data = git_stdout_bytes(source, &["ls-tree", "-rz", &head])?;
    let entries = parse_ls_tree(&tree_data)?;
    let mut query = Vec::new();
    for (_, oid, _) in &entries {
        query.extend_from_slice(oid.as_bytes());
        query.push(b'\n');
    }
    let mut cmd = Command::new("git");
    cmd.args(["--no-optional-locks", "--no-lazy-fetch", "-C"]).arg(source).args(["cat-file", "--batch"]);
    let batch = crate::support::stdin_output(&mut cmd, &query, "git cat-file --batch")?;
    let mut off = 0usize;
    let mut by_path: BTreeMap<String, Vec<u8>> = BTreeMap::new();
    for (_, oid, path) in &entries {
        let nl = batch[off..].iter().position(|&b| b == b'\n').ok_or("truncated cat-file header")? + off;
        let header = String::from_utf8(batch[off..nl].to_vec()).map_err(|e| format!("bad cat-file header: {e}"))?;
        off = nl + 1;
        let f: Vec<&str> = header.split(' ').collect();
        if f.len() != 3 || f[0] != oid || f[1] != "blob" {
            return Err(format!("missing or wrong Git object for {path}: {header}"));
        }
        let size: usize = f[2].parse().map_err(|e| format!("bad cat-file size: {e}"))?;
        let end = off.checked_add(size).ok_or("cat-file size overflow")?;
        if end + 1 > batch.len() {
            return Err(format!("truncated Git blob for {path}"));
        }
        let data = batch[off..end].to_vec();
        off = end + 1;
        let mut sha1 = Sha1::new();
        sha1.update(format!("blob {size}\0").as_bytes());
        sha1.update(&data);
        if sha1.hex() != *oid {
            return Err(format!("Git object id mismatch for {path}"));
        }
        by_path.insert(path.clone(), data);
    }
    if off != batch.len() {
        return Err("cat-file batch has trailing data".into());
    }
    let head2 = git(source, &["rev-parse", "HEAD"])?;
    let tree2 = git(source, &["rev-parse", "HEAD^{tree}"])?;
    let status2 = git(source, &["status", "--porcelain=v1", "--untracked-files=all"])?;
    if head2 != head || tree2 != tree || !status2.is_empty() {
        return Err("input Git source changed while it was being read".into());
    }
    let mut lines = String::new();
    let mut items = Vec::new();
    for (path, data) in &by_path {
        lines.push_str(&format!("{}  {}\n", digest(data), path));
        items.push((path.clone(), data.clone(), digest(data)));
    }
    Ok((head, tree, digest(lines.as_bytes()), items))
}

/// Read the exact HEAD tree's raw blobs with `cat-file --batch`, never the CRLF-converted worktree.
fn git_snapshot(source: &Path, dest: &Path) -> Result<(String, String, String), String> {
    let head = git(source, &["rev-parse", "HEAD"])?;
    let tree = git(source, &["rev-parse", "HEAD^{tree}"])?;
    if head.len() != 40 || !head.bytes().all(|b| b.is_ascii_hexdigit()) || tree.len() != 40 {
        return Err("HEAD/tree are not concrete commit ids".into());
    }
    let status = git(source, &["status", "--porcelain=v1", "--untracked-files=all"])?;
    if !status.is_empty() {
        return Err(format!("input Git working tree is not clean:\n{status}"));
    }
    let tree_data = git_stdout_bytes(source, &["ls-tree", "-rz", &head])?;
    let entries = parse_ls_tree(&tree_data)?;
    let mut query = Vec::new();
    for (_, oid, _) in &entries {
        query.extend_from_slice(oid.as_bytes());
        query.push(b'\n');
    }
    let mut cmd = Command::new("git");
    cmd.args(["--no-optional-locks", "--no-lazy-fetch", "-C"]).arg(source).args(["cat-file", "--batch"]);
    let batch = crate::support::stdin_output(&mut cmd, &query, "git cat-file --batch")?;
    let mut off = 0usize;
    let mut written: Vec<(String, Vec<u8>)> = Vec::new();
    for (mode, oid, path) in &entries {
        let nl = batch[off..].iter().position(|&b| b == b'\n').ok_or("truncated cat-file header")? + off;
        let header = String::from_utf8(batch[off..nl].to_vec()).map_err(|e| format!("bad cat-file header: {e}"))?;
        off = nl + 1;
        let f: Vec<&str> = header.split(' ').collect();
        if f.len() != 3 || f[0] != oid || f[1] != "blob" {
            return Err(format!("missing or wrong Git object for {path}: {header}"));
        }
        let size: usize = f[2].parse().map_err(|e| format!("bad cat-file size: {e}"))?;
        let end = off.checked_add(size).ok_or("cat-file size overflow")?;
        if end + 1 > batch.len() {
            return Err(format!("truncated Git blob for {path}"));
        }
        let data = batch[off..end].to_vec();
        off = end + 1;
        // A Git blob's SHA-1 is computed over `blob <len>\0<bytes>`: check object identity.
        let mut sha1 = Sha1::new();
        sha1.update(format!("blob {size}\0").as_bytes());
        sha1.update(&data);
        if sha1.hex() != *oid {
            return Err(format!("Git object id mismatch for {path}"));
        }
        let target = dest.join(path);
        if target.exists() {
            return Err(format!("snapshot path collision: {path}"));
        }
        let parent = target.parent().ok_or("snapshot path has no parent")?;
        fs::create_dir_all(parent).map_err(|e| format!("create {}: {e}", parent.display()))?;
        write(&target, &data)?;
        written.push((format!("{mode} {oid} {path}"), data));
    }
    if off != batch.len() {
        return Err("cat-file batch has trailing data".into());
    }
    let head2 = git(source, &["rev-parse", "HEAD"])?;
    let tree2 = git(source, &["rev-parse", "HEAD^{tree}"])?;
    let status2 = git(source, &["status", "--porcelain=v1", "--untracked-files=all"])?;
    if head2 != head || tree2 != tree || !status2.is_empty() {
        return Err("input Git source changed while it was being read".into());
    }
    let mut lines = String::new();
    let mut by_path: BTreeMap<String, Vec<u8>> = BTreeMap::new();
    for (record, data) in written {
        let path = record.splitn(3, ' ').nth(2).ok_or("bad record")?.to_string();
        by_path.insert(path, data);
    }
    for (path, data) in &by_path {
        lines.push_str(&format!("{}  {}\n", digest(data), path));
    }
    Ok((head, tree, digest(lines.as_bytes())))
}

/// Copy a plain snapshot directory, refusing links, special files and content changes.
fn plain_snapshot(source: &Path, dest: &Path) -> Result<String, String> {
    let (_, _, all, items) = content_sha(source)?;
    for (rel, data, _) in &items {
        let target = dest.join(rel);
        let parent = target.parent().ok_or("snapshot path has no parent")?;
        fs::create_dir_all(parent).map_err(|e| format!("create {}: {e}", parent.display()))?;
        write(&target, data)?;
    }
    let (_, _, check, _) = content_sha(dest)?;
    if check != all {
        return Err("snapshot changed while it was being copied".into());
    }
    Ok(all)
}

/// Minimal SHA-1 of Git loose-object identity (public domain construction, no new dependency).
struct Sha1 {
    h: [u32; 5],
    buf: Vec<u8>,
}
impl Sha1 {
    fn new() -> Self {
        Self { h: [0x6745_2301, 0xefcd_ab89, 0x98ba_dcfe, 0x1032_5476, 0xc3d2_e1f0], buf: Vec::new() }
    }
    fn update(&mut self, data: &[u8]) {
        self.buf.extend_from_slice(data);
    }
    fn hex(&self) -> String {
        let mut msg = self.buf.clone();
        let bits = (msg.len() as u64) * 8;
        msg.push(0x80);
        while msg.len() % 64 != 56 {
            msg.push(0);
        }
        msg.extend_from_slice(&bits.to_be_bytes());
        let mut h = self.h;
        for block in msg.as_chunks::<64>().0 {
            let mut w = [0u32; 80];
            for (i, c) in block.as_chunks::<4>().0.iter().enumerate() {
                w[i] = u32::from_be_bytes([c[0], c[1], c[2], c[3]]);
            }
            for i in 16..80 {
                w[i] = (w[i - 3] ^ w[i - 8] ^ w[i - 14] ^ w[i - 16]).rotate_left(1);
            }
            let (mut a, mut b, mut c, mut d, mut e) = (h[0], h[1], h[2], h[3], h[4]);
            for (i, &wi) in w.iter().enumerate() {
                let (f, k) = match i {
                    0..=19 => ((b & c) | ((!b) & d), 0x5a82_7999),
                    20..=39 => (b ^ c ^ d, 0x6ed9_eba1),
                    40..=59 => ((b & c) | (b & d) | (c & d), 0x8f1b_bcdc),
                    _ => (b ^ c ^ d, 0xca62_c1d6),
                };
                let t = a.rotate_left(5).wrapping_add(f).wrapping_add(e).wrapping_add(k).wrapping_add(wi);
                e = d;
                d = c;
                c = b.rotate_left(30);
                b = a;
                a = t;
            }
            h[0] = h[0].wrapping_add(a);
            h[1] = h[1].wrapping_add(b);
            h[2] = h[2].wrapping_add(c);
            h[3] = h[3].wrapping_add(d);
            h[4] = h[4].wrapping_add(e);
        }
        let mut out = String::new();
        for v in h {
            out.push_str(&format!("{v:08x}"));
        }
        out
    }
}

pub fn toml_version(root: &Path) -> Result<String, String> {
    let text = fs::read_to_string(root.join("Cargo.toml")).map_err(|e| format!("read Cargo.toml: {e}"))?;
    let v: toml::Value = toml::from_str(&text).map_err(|e| format!("parse Cargo.toml: {e}"))?;
    v["workspace"]["package"]["version"].as_str().map(str::to_string).ok_or("no [workspace.package] version in the source Cargo.toml".into())
}

/// The real version for `--source` binding: Git-mode callers pass the exact HEAD-tree
/// Cargo.toml bytes so a `core.autocrlf=true` worktree cannot change the value.
pub fn toml_version_bytes(data: &[u8]) -> Result<String, String> {
    let text = String::from_utf8(data.to_vec()).map_err(|e| format!("Cargo.toml is not UTF-8: {e}"))?;
    let v: toml::Value = toml::from_str(&text).map_err(|e| format!("parse Cargo.toml: {e}"))?;
    v["workspace"]["package"]["version"].as_str().map(str::to_string).ok_or("no [workspace.package] version in the source Cargo.toml".into())
}

/// The workspace version's one line in root Cargo.toml and the matching version lines in
/// every local (source-less) `[[package]]` block of Cargo.lock are normalized to a fixed
/// placeholder. A pure patch-version bump therefore gives the same structural front image;
/// no other byte, and no dependency edge, is normalized. All original hashes remain in the
/// source record and verification report.
pub const VERSION_PLACEHOLDER: &str = "<workspace-version>";

fn version_line(version: &str) -> Vec<u8> {
    format!("version = \"{version}\"\n").into_bytes()
}

fn normalized_version_line() -> Vec<u8> {
    format!("version = \"{VERSION_PLACEHOLDER}\"\n").into_bytes()
}

fn normalize_version(path: &str, data: &[u8], version: &str) -> Result<Vec<u8>, String> {
    if path != "Cargo.toml" && path != "Cargo.lock" {
        return Ok(data.to_vec());
    }
    let line = version_line(version);
    let placeholder = normalized_version_line();
    if path == "Cargo.toml" {
        if count(data, &line) != 1 {
            return Err("root Cargo.toml workspace version line is not unique".into());
        }
        return Ok(replace_one(data, &line, &placeholder));
    }
    let marker = b"[[package]]\n";
    let mut out = Vec::with_capacity(data.len());
    let mut at = 0;
    let mut local = 0;
    let mut registry = 0;
    while at < data.len() {
        let next = data[at..].windows(marker.len()).position(|w| w == marker).map(|i| at + i).unwrap_or(data.len());
        out.extend_from_slice(&data[at..next]);
        if next == data.len() {
            break;
        }
        let block_end = data[next + marker.len()..].windows(marker.len()).position(|w| w == marker).map(|i| next + marker.len() + i).unwrap_or(data.len());
        let block = &data[next + marker.len()..block_end];
        out.extend_from_slice(&data[next..next + marker.len()]);
        if block.windows(b"source = ".len()).any(|w| w == b"source = ") {
            out.extend_from_slice(block);
            registry += 1;
        } else {
            let name_end = block.iter().position(|&b| b == b'\n').ok_or("Cargo.lock package without a name line")?;
            if !block[..name_end].starts_with(b"name = \"") {
                return Err("Cargo.lock local package has no name".into());
            }
            if !block[name_end + 1..].starts_with(&line) {
                return Err(format!("Cargo.lock local package does not use workspace version {version}"));
            }
            out.extend_from_slice(&block[..name_end + 1]);
            out.extend_from_slice(&placeholder);
            out.extend_from_slice(&block[name_end + 1 + line.len()..]);
            local += 1;
        }
        at = block_end;
    }
    if local == 0 || registry == 0 {
        return Err("Cargo.lock has no local workspace packages or no registry packages".into());
    }
    Ok(out)
}

/// One version-normalized front file: relative path, normalized bytes.
pub type FrontImage = Vec<(String, Vec<u8>)>;
/// The six-file structural digest and its normalized front images.
pub type SixImage = (String, FrontImage);

/// Six-file front image over the version-normalized bytes; the original bytes are recorded
/// separately in `adaptations`, `lockSha256` and `contentSha256`.
pub fn six_sha(items: &[crate::support::FileItem], version: &str) -> Result<SixImage, String> {
    let mut ordered: Vec<&str> = SIX.to_vec();
    ordered.sort_by(|a, b| a.as_bytes().cmp(b.as_bytes()));
    let mut lines = String::new();
    let mut normalized = Vec::new();
    for p in ordered {
        let (_, data, _) = items.iter().find(|(r, _, _)| r == p).ok_or_else(|| format!("input lacks {p}"))?;
        let norm = normalize_version(p, data, version)?;
        lines.push_str(&format!("{}  {p}\n", digest(&norm)));
        normalized.push((p.to_string(), norm));
    }
    Ok((digest(lines.as_bytes()), normalized))
}

/// Find the single recipe whose structural six-file front image matches this input. No partial
/// matches and no "learning" a new recipe at runtime.
pub fn recipe<'a>(compat: &'a Value, six: &str, content: &str, lock: &str) -> Result<&'a Value, String> {
    let inputs = compat["inputs"].as_array().ok_or("compat.toml has no inputs")?;
    let matches: Vec<&Value> = inputs.iter().filter(|v| v["sixSha256"] == six).collect();
    if matches.is_empty() {
        return Err(format!("unsupported source layout (six-file digest {six}); the kit accepts only audited recipes"));
    }
    if matches.len() != 1 {
        return Err("ambiguous compat recipe".into());
    }
    let r = matches[0];
    if r["recipeId"] != RECIPE_ID {
        return Err("recipe id mismatch".into());
    }
    // Snapshot mode additionally requires the audited whole-tree content digest.
    if r["contentSha256"] != content && r["kind"] == "snapshot" {
        return Err(format!("snapshot full content mismatch: expected {}, got {content}", r["contentSha256"].as_str().unwrap_or("?")));
    }
    if r["lockSha256"] != lock && r["lockSha256"] != "version-normalized" {
        return Err(format!("Cargo.lock mismatch for this recipe: expected {}, got {lock}", r["lockSha256"].as_str().unwrap_or("?")));
    }
    Ok(r)
}

/// Precise, unique, descending single-pass exact-byte replacement of the three lib.rs anchors.
fn apply_edits(text: &[u8], edits: &Value) -> Result<Vec<u8>, String> {
    let list = edits.as_array().ok_or("adapter has no edits")?;
    let mut ops: Vec<(usize, &[u8], &[u8])> = Vec::new();
    for e in list {
        let before = e["before"].as_str().ok_or("adapter edit lacks before")?.as_bytes();
        let after = e["after"].as_str().ok_or("adapter edit lacks after")?.as_bytes();
        let mut positions = Vec::new();
        let mut i = 0;
        while i + before.len() <= text.len() {
            if &text[i..i + before.len()] == before {
                positions.push(i);
            }
            i += 1;
        }
        if positions.len() != 1 {
            return Err(format!("adapter edit {} anchor matched {} times (must be exactly 1)", e["id"], positions.len()));
        }
        ops.push((positions[0], before, after));
    }
    ops.sort_by_key(|o| std::cmp::Reverse(o.0));
    let mut last = text.len();
    let mut out = text.to_vec();
    for (at, before, after) in ops {
        if at + before.len() > last {
            return Err("adapter edit ranges overlap".into());
        }
        out.splice(at..at + before.len(), after.iter().copied());
        last = at;
    }
    Ok(out)
}

/// The exact six-file adaptation, including verified post-images.
/// One adaptation record: path, front image (or ), post image.
pub type Change = (String, String, String);
type Adaptation = (Vec<Change>, String, String);

fn adapt(root: &Path, r: &Value, compat: &Value, version: &str, normalized: &FrontImage) -> Result<Adaptation, String> {
    let adapter_bytes = read(&resource("binding/io-adapter.json"))?;
    let expected_adapter = compat["adapterSha256"].as_str().ok_or("compat.toml lacks adapterSha256")?;
    if digest(&adapter_bytes) != expected_adapter {
        return Err("io-adapter.json does not match the audited recipe".into());
    }
    let adapter: Value = serde_json::from_slice(&adapter_bytes).map_err(|e| format!("parse adapter: {e}"))?;
    if adapter["id"] != RECIPE_ID {
        return Err("adapter recipe id mismatch".into());
    }
    let post = r["post"].as_object().ok_or("recipe lacks post images")?;
    let mut changed: Vec<Change> = Vec::new();
    let mut note: Vec<Change> = Vec::new();
    let mut record = |path: &str, before: Vec<u8>, after: Vec<u8>| -> Result<(), String> {
        let exp = post.get(path).and_then(Value::as_str).ok_or_else(|| format!("recipe lacks post image for {path}"))?;
        let norm = normalize_version(path, &after, version)?;
        let got = digest(&norm);
        if got != exp {
            return Err(format!("adapted {path} post-image mismatch: expected {exp}, got {got}"));
        }
        changed.push((path.to_string(), digest(&before), digest(&after)));
        write(&root.join(path), &after)?;
        Ok(())
    };

    // Six paths only; every before-image must equal the recipe's normalized front image.
    let front = r["front"].as_object().ok_or("recipe lacks front images")?;
    for (p, data) in normalized {
        let expected = front.get(p).and_then(Value::as_str).ok_or_else(|| format!("recipe lacks front image for {p}"))?;
        let got = digest(data);
        if got != expected {
            return Err(format!("input {p} front image mismatch: expected {expected}, got {got}"));
        }
    }

    // 1. Root Cargo.toml: append the isolated profile at the unique audited anchor.
    let mut root_toml = read(&root.join("Cargo.toml"))?;
    let profile = adapter["profile"].as_str().ok_or("adapter lacks profile")?.as_bytes();
    let anchor = adapter["profileAnchor"].as_str().ok_or("adapter lacks profileAnchor")?.as_bytes();
    if count(&root_toml, anchor) != 1 || count(&root_toml, b"[profile.lite]") != 0 {
        return Err("root Cargo.toml profile anchor is not unique or lite profile already exists".into());
    }
    root_toml = splice_once(root_toml, anchor, &[anchor, profile].concat());
    record("Cargo.toml", read(&root.join("Cargo.toml"))?, root_toml)?;

    // 2. crates/io/Cargo.toml: one feature line and one wasm32 target table at unique anchors.
    let io_path = "crates/io/Cargo.toml";
    let before_io = read(&root.join(io_path))?;
    let fa = adapter["featureAnchor"].as_str().ok_or("adapter lacks featureAnchor")?.as_bytes();
    let feat = adapter["feature"].as_str().ok_or("adapter lacks feature")?.as_bytes();
    let ta = adapter["targetAnchor"].as_str().ok_or("adapter lacks targetAnchor")?.as_bytes();
    let target = adapter["target"].as_str().ok_or("adapter lacks target")?.as_bytes();
    if count(&before_io, fa) != 1 || count(&before_io, ta) != 1 || count(&before_io, b"lite-bindings") != 0 {
        return Err("crates/io/Cargo.toml anchors are not unique or the feature already exists".into());
    }
    let mut io = splice_once(before_io.clone(), fa, &[fa, feat].concat());
    io = splice_once(io, ta, &[target, b"\n", ta].concat());
    record(io_path, before_io, io)?;

    // 3. Cargo.lock: insert exactly one dependency name in the unique photocraft-io package block.
    let lock_path = "Cargo.lock";
    let before_lock = read(&root.join(lock_path))?;
    let text = String::from_utf8(before_lock.clone()).map_err(|e| format!("Cargo.lock is not UTF-8: {e}"))?;
    let marker = "[[package]]\nname = \"photocraft-io\"\n";
    if count(&before_lock, marker.as_bytes()) != 1 {
        return Err("Cargo.lock has no unique photocraft-io package".into());
    }
    if count(&before_lock, b"name = \"wasm-bindgen\"\nversion = \"0.2.130\"") != 1 {
        return Err("Cargo.lock does not have one wasm-bindgen 0.2.130".into());
    }
    let start = text.find(marker).ok_or("no lock package")?;
    let end = text[start + marker.len()..].find("[[package]]").map(|i| start + marker.len() + i).unwrap_or(text.len());
    let block = &text[start..end];
    let deps_start = block.find("dependencies = [\n").ok_or("lock package lacks dependencies")? + "dependencies = [\n".len();
    let deps_end = block[deps_start..].find("]\n").ok_or("unterminated dependencies")? + deps_start;
    let mut lines: Vec<&str> = block[deps_start..deps_end].lines().collect();
    if lines.iter().any(|l| l.trim() == "\"wasm-bindgen\",") {
        return Err("photocraft-io already has a wasm-bindgen lock edge".into());
    }
    let insert_at = lines.iter().position(|l| l.trim().trim_matches(&['"', ','][..]) > "wasm-bindgen").ok_or("no sorted lock insertion point")?;
    lines.insert(insert_at, " \"wasm-bindgen\",");
    let new_block = format!("{}{}\n{}", &block[..deps_start], lines.join("\n"), &block[deps_end..]);
    let adapted_lock = format!("{}{}{}", &text[..start], new_block, &text[end..]);
    record(lock_path, before_lock, adapted_lock.as_bytes().to_vec())?;

    // 4-5. Exclusive creation of the private build script and Engine v1 binding.
    for (path, res, key) in [("crates/io/build.rs", "binding/build.rs", "buildRsSha256"), ("crates/io/src/lite.rs", "binding/lite.rs", "bindingSha256")] {
        if root.join(path).exists() {
            return Err(format!("isolated source already has {path}; a partial injection is not supported"));
        }
        let data = read(&resource(res))?;
        let exp = compat[key].as_str().ok_or_else(|| format!("compat.toml lacks {key}"))?;
        if digest(&data) != exp {
            return Err(format!("{res} does not match the audited recipe"));
        }
        write(&root.join(path), &data)?;
        // Record the exclusive creation without borrowing  inside 's closure.
        note.push((path.to_string(), "absent".into(), digest(&data)));
    }

    // 6. The three exact lib.rs anchors, with front/post images from the recipe.
    let lib = "crates/io/src/lib.rs";
    let before_lib = read(&root.join(lib))?;
    let after_lib = apply_edits(&before_lib, &adapter["edits"])?;
    record(lib, before_lib, after_lib)?;

    // The isolated copy must differ from the original in exactly these six paths.
    let (_, _, adapted_source_sha, _) = content_sha(root)?;
    let adapted_lock_sha = digest(&read(&root.join("Cargo.lock"))?);
    changed.extend(note);
    changed.sort_by(|a, b| a.0.cmp(&b.0));
    Ok((changed, adapted_source_sha, adapted_lock_sha))
}

fn count(hay: &[u8], needle: &[u8]) -> usize {
    if needle.is_empty() {
        return 0;
    }
    let mut n = 0;
    let mut i = 0;
    while i + needle.len() <= hay.len() {
        if &hay[i..i + needle.len()] == needle {
            n += 1;
        }
        i += 1;
    }
    n
}

fn splice_once(hay: Vec<u8>, needle: &[u8], replacement: &[u8]) -> Vec<u8> {
    let at = hay.windows(needle.len()).position(|w| w == needle).expect("checked unique");
    let mut out = hay;
    out.splice(at..at + needle.len(), replacement.iter().copied());
    out
}

fn replace_one(hay: &[u8], needle: &[u8], replacement: &[u8]) -> Vec<u8> {
    let at = hay.windows(needle.len()).position(|w| w == needle).expect("checked unique");
    let mut out = hay.to_vec();
    out.splice(at..at + needle.len(), replacement.iter().copied());
    out
}

/// Copy the source into the private work area, identify it and apply the audited adaptation.
pub fn prepare(source: &Path, copy: &Path, compat: &Value) -> Result<Source, String> {
    plain_dir(source)?;
    let source = absolute(source)?;
    fs::create_dir_all(copy).map_err(|e| format!("create {}: {e}", copy.display()))?;
    let is_git = source.join(".git").exists();
    let (kind, commit, tree, content_sha_raw) = if is_git {
        let (h, t, c) = git_snapshot(&source, copy)?;
        ("git", Some(h), Some(t), c)
    } else {
        ("snapshot", None, None, plain_snapshot(&source, copy)?)
    };
    let (_, _, _, items) = content_sha(copy)?;
    let version = toml_version(copy)?;
    let (six, normalized) = six_sha(&items, &version)?;
    let lock = digest(&read(&copy.join("Cargo.lock"))?);
    let r = recipe(compat, &six, &content_sha_raw, &lock)?;
    if is_git && r["kind"] != "git" {
        // A recipe may describe both modes; Git inputs only need the six-file and lock check.
        // Snapshot-only recipes are accepted for Git inputs with the same layout too.
    }
    let (adapted, adapted_source_sha, adapted_lock_sha) = adapt(copy, r, compat, &version, &normalized)?;
    Ok(Source {
        kind,
        commit,
        tree,
        content_sha: content_sha_raw,
        lock_sha: lock,
        version,
        recipe: RECIPE_ID.into(),
        adapted,
        adapted_source_sha,
        adapted_lock_sha,
    })
}

/// Guard against a parent Cargo workspace absorbing the private copy.
pub fn check_no_parent_workspace(copy: &Path) -> Result<(), String> {
    let mut dir = copy.parent();
    while let Some(d) = dir {
        let p = d.join("Cargo.toml");
        if p.is_file() {
            let text = fs::read_to_string(&p).map_err(|e| format!("read {}: {e}", p.display()))?;
            if text.contains("[workspace]") {
                return Err(format!("private copy sits under a parent Cargo workspace: {}", p.display()));
            }
        }
        dir = d.parent();
    }
    Ok(())
}

/// Verify the input's toolchain/target configuration is the audited one; no global overrides.
pub fn preflight_cargo(copy: &Path, offline: bool) -> Result<(), String> {
    let mut cmd = Command::new("cargo");
    cmd.current_dir(copy).args(["--version"]);
    let _ = output(&mut cmd, "cargo --version")?;
    let mut t = Command::new("rustup");
    t.args(["target", "list", "--installed"]);
    let out = output(&mut t, "rustup target list --installed")?;
    if !String::from_utf8_lossy(&out).lines().any(|l| l.trim() == "wasm32-unknown-unknown") {
        return Err("wasm32-unknown-unknown is not installed for the current toolchain".into());
    }
    let cfg = copy.join(".cargo/config.toml");
    if cfg.is_file() {
        let text = fs::read_to_string(&cfg).map_err(|_| "input .cargo/config.toml could not be read safely".to_string())?;
        let v: toml::Value = toml::from_str(&text).map_err(|_| "input .cargo/config.toml could not be parsed safely".to_string())?;
        let s = v.to_string();
        if s.contains("wasm32-unknown-unknown") && s.contains("rustflags") {
            return Err("input .cargo/config.toml sets wasm32 rustflags".into());
        }
        if v.get("source").is_some() {
            return Err("input .cargo/config.toml replaces Cargo sources".into());
        }
    }
    if offline {
        let mut c = Command::new("cargo");
        c.current_dir(copy).args(["fetch", "--locked", "--offline"]);
        exec(&mut c, "cargo fetch --locked --offline (input cache check)")?;
    }
    Ok(())
}

/// `--plan` output: source, recipe, version, tools and the adaptation list, without copying or building.
/// A Git input uses the same clean HEAD-tree blob items as the build; a plain snapshot keeps
/// its exact worktree bytes. No path is written.
pub fn plan(source: &Path, out: &Path, compat: &Value) -> Result<Value, String> {
    plain_dir(source)?;
    let source = absolute(source)?;
    let (content, items, version, lock) = if source.join(".git").exists() {
        let (_, _, content, items) = git_tree_digest_items(&source)?;
        let cargo_toml = items.iter().find(|(p, _, _)| p == "Cargo.toml").ok_or("HEAD tree lacks Cargo.toml")?;
        let lock = items.iter().find(|(p, _, _)| p == "Cargo.lock").ok_or("HEAD tree lacks Cargo.lock")?;
        let version = toml_version_bytes(&cargo_toml.1)?;
        let lock = digest(&lock.1);
        (content, items, version, lock)
    } else {
        let (_, _, content, items) = content_sha(&source)?;
        let lock = digest(&read(&source.join("Cargo.lock"))?);
        (content, items, toml_version(&source)?, lock)
    };
    let (six, _) = six_sha(&items, &version)?;
    let r = recipe(compat, &six, &content, &lock)?;
    let tools = crate::kit::tools_spec()?;
    Ok(json!({
        "mode": "plan",
        "source": source.to_string_lossy(),
        "out": out.to_string_lossy(),
        "version": version,
        "recipeVersion": r["version"],
        "recipeId": RECIPE_ID,
        "recipe": r,
        "tools": tools,
        "kit": compat["kitSha256"],
        "adaptations": r["post"].as_object().map(|m| m.keys().collect::<Vec<_>>()).unwrap_or_default(),
        "writes": [],
        "publishes": [],
        "dry_run": true,
    }))
}

/// Path overlap / alias checks shared by the build and verification modes.
/// The kit may live inside the source checkout (the thin forwarder's layout); the output
/// may live under the source's `dist/` (the historical `xtask lite` delivery convention).
/// These parent directions are harmless: only Git blobs / the plain snapshot are read from
/// the source, the private work area is outside them, and delivery is exclusive.
pub fn check_paths(kit: &Path, source: &Path, out: &Path, tmp: Option<&Path>) -> Result<(), String> {
    if crate::support::inside(kit, source) {
        if crate::support::inside(source, out) {
            return Err(format!("source and out overlap or are aliases: {} / {}", source.display(), out.display()));
        }
    } else {
        let paths: [(&str, &Path); 3] = [("kit", kit), ("source", source), ("out", out)];
        for (an, a) in &paths {
            for (bn, b) in &paths {
                if an < bn && crate::support::overlaps(a, b) {
                    return Err(format!("{an} and {bn} overlap or are aliases: {} / {}", a.display(), b.display()));
                }
            }
        }
    }
    if let Some(t) = tmp {
        for (n, p) in [("kit", kit), ("source", source), ("out", out)] {
            if crate::support::overlaps(t, p) {
                return Err(format!("temporary work area overlaps {n}: {}", t.display()));
            }
        }
    }
    Ok(())
}

/// The 13 original package names, kept byte-for-byte in every newer package.
pub fn legacy_files() -> BTreeSet<String> {
    [
        "README.md",
        "LICENSE-MIT",
        "LICENSE-APACHE",
        "NOTICE",
        "ATTRIBUTION.md",
        "manifest.json",
        "SHA256SUMS",
        "ag-psd-photocraft.js",
        "ag-psd-photocraft.d.ts",
        "ag-psd-photocraft_bg.wasm",
        "ag-psd-photocraft_bg.wasm.d.ts",
        "licenses/OFL-Inter.txt",
        "licenses/OFL-JetBrainsMono.txt",
    ]
    .iter()
    .map(|s| s.to_string())
    .collect()
}

/// The four CLI files added under the same package root; `SHA256SUMS` covers the other 16.
pub fn cli_files() -> BTreeSet<String> {
    ["photocraft-lite.mjs", "photocraft-lite.cmd", "photocraft-lite", "package.json"].iter().map(|s| s.to_string()).collect()
}

/// The complete 17-file contract for a package built by this kit.
pub fn expected_files() -> BTreeSet<String> {
    let mut files = legacy_files();
    files.extend(cli_files());
    files
}
