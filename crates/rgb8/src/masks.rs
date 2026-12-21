//! Sampling at document coordinates, before any GPU upload conversions.

use cache::FORMAT;
use photocraft_doc::{Layer, LayerContent};
use photocraft_geom::Rect;
use photocraft_raster::Surface;

pub mod cache;
mod feather;
pub use feather::GroupFeather;

/// Masks applied after both the source and its effects have been drawn.
pub fn hides_effects(layer: &Layer) -> bool {
    let a = &layer.advanced;
    crate::policy::has_effects(layer)
        && ((a.layer_mask_hides_effects && layer.mask.as_ref().is_some_and(|m| m.enabled))
            || (a.vector_mask_hides_effects && layer.vector_mask.as_ref().is_some_and(|m| m.enabled)))
}

/// Use the same mask inputs for the final mix and its support query.
pub fn hiding(layer: &Layer) -> Option<Layer> {
    if !hides_effects(layer) {
        return None;
    }
    let a = &layer.advanced;
    let mut only = Layer::new(layer.name.clone(), LayerContent::Raster(photocraft_raster::Surface::new(photocraft_color::PixelFormat::RGBA32F)));
    only.id = layer.id;
    only.mask = layer.mask.clone().filter(|_| a.layer_mask_hides_effects);
    only.vector_mask = layer.vector_mask.clone().filter(|_| a.vector_mask_hides_effects);
    Some(only)
}

/// The effective pixel and vector mask, using a canvas-wide surface for feathered edges.
pub fn sample(
    layer: &photocraft_doc::Layer,
    rect: Rect,
    feathered: Option<photocraft_raster::Surface>,
    vector: impl FnOnce(&photocraft_doc::VectorMask) -> Vec<f32>,
) -> Option<Vec<f32>> {
    // Feathers blur across tiles: read the cached, canvas-wide combined mask.
    if let Some(s) = feathered {
        let mut v = photocraft_raster::scratch::take_cap(rect.width() as usize * rect.height() as usize);
        s.read_region_into(rect, &mut v);
        return Some(v);
    }
    let vector = layer.vector_mask.as_ref().map(vector);
    let Some(m) = layer.mask.as_ref() else { return vector };
    let mut v = photocraft_raster::scratch::take_cap(rect.width() as usize * rect.height() as usize);
    m.values_into(rect, &mut v);
    if let Some(vm) = vector {
        for (a, b) in v.iter_mut().zip(vm) {
            *a *= b;
        }
    }
    Some(v)
}

/// The dense working set a mask build may allocate: coverage, pixel-mask values and blur scratch,
/// one `f32` plane each over the block being built.
pub const MAX_MASK_WORKING_BYTES: u64 = 512 << 20;

/// Build one U16 mask in bounded windows. A feathered mask reads its halo
/// around each window, a hard mask reads only the window itself.
pub fn build_blocks(area: Rect, default: f32, budget: u64, halo: usize, sample: impl Fn(Rect) -> Vec<f32>) -> Surface {
    let mut s = Surface::with_default(FORMAT, &[default]);
    if area.is_empty() {
        return s;
    }
    // Bound the transient dense working set: building f32 planes over a whole 50 MP mask would
    // take gigabytes. Over the budget, build square blocks, each blurred with the feather's
    // reach of mask around it, so every block gets the values one dense build would (#17060).
    let samples = budget / (std::mem::size_of::<f32>() as u64 * 3);
    let (w, h) = (u64::from(area.width()), u64::from(area.height()));
    let (step_x, step_y, reach) = if w.saturating_mul(h) <= samples {
        (w, h, 0)
    } else {
        let reach = halo as u64;
        // Never below 64 px, so a tiny budget still makes progress; the real budget leaves
        // square blocks of about 690 px even at the 1000 px feather limit.
        let square = samples.isqrt().saturating_sub(reach.saturating_mul(2)).max(64);
        // Bands spanning the smaller side need no halo along it, and cost far less than squares.
        let band = |span: u64| (span.saturating_mul(64 + 2 * reach) <= samples).then(|| (samples / span).saturating_sub(2 * reach).max(64));
        match if w <= h { band(w) } else { band(h) } {
            Some(len) if w <= h => (w, len, reach),
            Some(len) => (len, h, reach),
            None => (square, square, reach),
        }
    };
    let (step_x, step_y) = (i32::try_from(step_x).unwrap_or(i32::MAX), i32::try_from(step_y).unwrap_or(i32::MAX));
    let reach = i32::try_from(reach).unwrap_or(i32::MAX);
    let mut y0 = area.y0;
    while y0 < area.y1 {
        let y1 = y0.saturating_add(step_y).min(area.y1);
        let mut x0 = area.x0;
        while x0 < area.x1 {
            let x1 = x0.saturating_add(step_x).min(area.x1);
            let block = Rect::new(x0, y0, x1, y1);
            let context = Rect::new(x0.saturating_sub(reach), y0.saturating_sub(reach), x1.saturating_add(reach), y1.saturating_add(reach)).intersect(&area);
            let v = sample(context);
            if context == block {
                s.write_region(block, &v);
            } else {
                let (cw, bw) = (context.width() as usize, block.width() as usize);
                let left = (block.x0 - context.x0) as usize;
                let inner: Vec<f32> = (block.y0..block.y1)
                    .flat_map(|y| {
                        let start = (y - context.y0) as usize * cw + left;
                        v.get(start..start + bw).unwrap_or_default().iter().copied()
                    })
                    .collect();
                s.write_region(block, &inner);
            }
            x0 = x1;
        }
        y0 = y1;
    }
    s
}
