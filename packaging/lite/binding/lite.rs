//! PhotoCraft Lite: the headless, single-purpose WASM entry over the real I/O and CPU compositor.
//!
//! This private module is compiled only for `cargo xtask lite`'s one-off `cargo rustc` call
//! (`--features lite-bindings -- --cfg photocraft_lite_entry`). Interface version 1 keeps the
//! existing consumer's ABI: wasm-bindgen 0.2.130 exports `interface_version`, `Engine` with
//! `new`/`version`/`register_font`/`has_font`/`text_bounds`/`render_png`/`disable`, plus the
//! generated `free` and glue. No new Rust public API and no new engine command.
//!
//! Import is fixed to PSD bytes (`render.psd`) through the same `import_psd` stages, admission
//! budgets and `text_import::prepare` as an ordinary PSD open. Export is fixed to flat PNG through
//! the same `checked_export_stages` wrapper and `flat::export_flat_with_renderer`. The generic
//! format dispatch, extension override and other encoders remain untouched for everyone else.

use std::sync::Mutex;

use wasm_bindgen::prelude::*;

use crate::{BandRenderer, ExportOptions, ImportOptions, ImportResult, PsdFile, checked_export_stages_v025 as checked_export_stages, checked_import, flat, import_psd};
use photocraft_doc::LayerContent;
use photocraft_doc::layer_tree::LayerTree;

/// Interface version 1, not the product version.
pub const INTERFACE_VERSION: u32 = 1;

/// Escape one JSON string value.
fn escape(s: &str) -> String {
    let mut out = String::from("\"");
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            c if (c as u32) < 0x20 => out.push_str(&format!("\\u{:04x}", c as u32)),
            c => out.push(c),
        }
    }
    out.push('"');
    out
}

fn strings(items: &[String]) -> String {
    format!("[{}]", items.iter().map(|s| escape(s)).collect::<Vec<_>>().join(","))
}

/// Swaps this Engine's private text engine into `photocraft_text::shared()` for one import,
/// restores it on both success and ordinary error, and never holds the lock while the importer
/// runs (`text_import::prepare` locks `shared()` itself). A WebAssembly trap cannot run `Drop`;
/// the JS host then discards the instance and calls `disable` on a surviving handle.
struct Restore<'a>(&'a mut photocraft_text::TextEngine);

impl Drop for Restore<'_> {
    fn drop(&mut self) {
        let shared = photocraft_text::shared();
        let mut guard = shared.lock().unwrap_or_else(|e| e.into_inner());
        std::mem::swap(&mut *guard, self.0);
    }
}

/// Import PSD bytes with the private text engine swapped into the shared slot for the duration.
/// The lock is released before `import_psd` (and therefore `text_import::prepare`) runs.
fn import(bytes: &[u8], eng: &mut photocraft_text::TextEngine) -> Result<ImportResult, JsValue> {
    {
        let shared = photocraft_text::shared();
        let mut guard = shared.lock().unwrap_or_else(|e| e.into_inner());
        std::mem::swap(&mut *guard, eng);
    }
    let restore = Restore(eng);
    let opts = ImportOptions::default();
    let ctl = &photocraft_raster::Interrupt::NONE;
    let (result, _damaged) = checked_import("render.psd", &opts, ctl, |damaged| {
        import_psd("render.psd", ctl, damaged, &opts, |want, recover| PsdFile::from_bytes_and_merged_preflight(bytes, want, recover))
    })
    .map_err(|e| JsValue::from_str(&format!("import: {e}")))?;
    drop(restore);
    Ok(result)
}

/// The text layers' `cache.content_bounds()` in document coordinates, JSON v1.
fn text_bounds_with(bytes: &[u8], eng: &mut photocraft_text::TextEngine) -> Result<String, JsValue> {
    let result = import(bytes, eng)?;
    let mut out: Vec<String> = Vec::new();
    collect(&result.document.layers, &mut out);
    Ok(format!("{{\"version\":{},\"warnings\":{},\"text\":[{}]}}", INTERFACE_VERSION, strings(&result.warnings), out.join(",")))
}

fn collect(tree: &LayerTree, out: &mut Vec<String>) {
    fn visit(layers: &[photocraft_doc::Layer], out: &mut Vec<String>) {
        for l in layers {
            if let LayerContent::Text(t) = &l.content {
                let b = t.cache.as_ref().map(|c| c.content_bounds()).map(|r| format!("[{},{},{},{}]", r.x0, r.y0, r.x1, r.y1)).unwrap_or_else(|| "null".into());
                out.push(format!("{{\"name\":{},\"text\":{},\"family\":{},\"bounds\":{}}}", escape(&l.name), escape(&t.text), escape(&t.font_family), b));
            }
            if let LayerContent::Group(g) = &l.content {
                visit(&g.children, out);
            }
        }
    }
    visit(tree, out);
}

/// Import, composite with the CPU renderer and encode PNG, reusing the same export wrapper as
/// [`crate::export`]. An import that warned about skipped or missing text is refused: exporting it
/// would silently drop a text redraw.
fn render_with(bytes: &[u8], eng: &mut photocraft_text::TextEngine) -> Result<Vec<u8>, JsValue> {
    let result = import(bytes, eng)?;
    if result.warnings.iter().any(|w| w.contains("text") && (w.contains("skipped") || w.contains("missing"))) {
        return Err(JsValue::from_str("import skipped required text redraw"));
    }
    let doc = &result.document;
    let opts = ExportOptions::default();
    let ctl = &photocraft_raster::Interrupt::NONE;
    ctl.check().map_err(|_| JsValue::from_str("export: cancelled"))?;
    photocraft_compose::discard_unreadable_pixel_caches();
    doc.scratch_health().map_err(|e| JsValue::from_str(&format!("export: {e}")))?;
    let scratch_generation = photocraft_raster::spill::read_error_generation();
    let renderer: Option<&mut dyn BandRenderer> = None;
    let encoded = checked_export_stages(doc, scratch_generation, renderer, |r| {
        Ok(flat::export_flat_with_renderer(doc, photocraft_codecs::Format::Png, &opts, ctl, r)?.into())
    })
    .map_err(|e| JsValue::from_str(&format!("export: {e}")))?;
    ctl.check().map_err(|_| JsValue::from_str("export: cancelled"))?;
    ctl.progress(1.0);
    encoded.encoded.into_bytes().map_err(|e| JsValue::from_str(&format!("export: {e}")))
}

#[wasm_bindgen]
pub struct Engine {
    engine: Mutex<photocraft_text::TextEngine>,
    failed: bool,
}

#[wasm_bindgen]
impl Engine {
    #[wasm_bindgen(constructor)]
    pub fn new() -> Engine {
        Engine { engine: Mutex::new(photocraft_text::TextEngine::new()), failed: false }
    }

    pub fn version(&self) -> u32 {
        INTERFACE_VERSION
    }

    /// Register one font file; returns the family names it provides.
    pub fn register_font(&mut self, bytes: Vec<u8>) -> String {
        let mut e = self.engine.lock().unwrap_or_else(|e| e.into_inner());
        strings(&e.register_font_data(bytes))
    }

    pub fn has_font(&mut self, family: &str) -> bool {
        let mut e = self.engine.lock().unwrap_or_else(|e| e.into_inner());
        e.has_family(family)
    }

    /// Import + text cache bounds (JSON), no pixels.
    pub fn text_bounds(&mut self, bytes: &[u8]) -> Result<String, JsValue> {
        if self.failed {
            return Err(JsValue::from_str("engine disabled after a trap"));
        }
        let mut e = self.engine.lock().unwrap_or_else(|e| e.into_inner());
        text_bounds_with(bytes, &mut e)
    }

    /// Import, composite with the CPU renderer and encode PNG.
    pub fn render_png(&mut self, bytes: &[u8]) -> Result<Vec<u8>, JsValue> {
        if self.failed {
            return Err(JsValue::from_str("engine disabled after a trap"));
        }
        let mut e = self.engine.lock().unwrap_or_else(|e| e.into_inner());
        render_with(bytes, &mut e)
    }

    /// Mark this instance unusable (called by JS after a WebAssembly trap).
    pub fn disable(&mut self) {
        self.failed = true;
    }
}

#[wasm_bindgen]
pub fn interface_version() -> u32 {
    INTERFACE_VERSION
}
