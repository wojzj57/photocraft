//! Declares the one-off cfg used by the PhotoCraft Lite WASM entry build.
//!
//! Only `cargo xtask lite` passes `--cfg photocraft_lite_entry` (for a single `cargo rustc`
//! invocation), so ordinary workspace builds, `cargo xtask wasm` and the complete Web app never
//! see the Lite exports even when the `lite-bindings` feature is enabled in the same crate graph.

fn main() {
    println!("cargo:rerun-if-changed=build.rs");
    println!("cargo::rustc-check-cfg=cfg(photocraft_lite_entry)");
}
