//! A layer's effective mask (pixel mask × vector mask, each feathered) as one surface, for
//! backends that sample masks from textures (the GPU compositor) and for feathered masks on the
//! CPU. Rasterising a vector mask costs a path coverage pass and feathering a blur, so results
//! are cached per mask state; unchanged masks return the same tiles (cheap to clone, and the
//! GPU sees no change). Retention is bounded by both entry count and accounted pixel bytes;
//! [`purge_cache`] drops cached masks and prevents older builds from refilling the cache.

use photocraft_doc::Layer;
use photocraft_geom::Rect;
use photocraft_raster::Surface;
use photocraft_rgb8::masks::{MAX_MASK_WORKING_BYTES, cache};

pub(crate) fn purge() {
    cache::purge()
}

/// Accounted pixel-byte limit of the combined-mask cache. Five 50 MP U8 input/U16 result pairs
/// fit, while the hard cap still bounds retention for larger documents or more active masks.
pub const CACHE_BUDGET: usize = cache::CACHE_BUDGET;

/// Pixel bytes accounted for by the combined-mask cache. This conservatively includes source
/// tiles and counts tiles shared across entries more than once; it is not process memory use.
pub fn cache_bytes() -> usize {
    cache::cache_bytes()
}

/// Drop every cached combined mask (Edit › Purge › All), returning its accounted pixel bytes.
/// Callers may still hold returned surfaces, so this is not a measure of freed process memory.
pub fn purge_cache() -> usize {
    cache::purge_cache()
}

pub use photocraft_vector::feather::feather_sigma;
use photocraft_vector::feather::gaussian;

/// Whether `layer` has an enabled mask with a feather (rendered through [`combined_mask`]).
pub fn has_feather(layer: &Layer) -> bool {
    layer.mask.as_ref().is_some_and(|m| m.enabled && feather_sigma(m.feather) > 0.0)
        || layer.vector_mask.as_ref().is_some_and(|v| v.enabled && feather_sigma(v.feather) > 0.0)
}

/// How far past a change to `layer`'s pixel mask the composite can change: its feather blurs the
/// change outwards by this many pixels (`photocraft_vector::feather::grow`). 0 without an enabled,
/// feathered pixel mask. A brush dab's own rect misses this halo, so redraws must add it (#11351).
pub fn pixel_feather_reach(layer: &Layer) -> i32 {
    match &layer.mask {
        Some(m) if m.enabled && feather_sigma(m.feather) > 0.0 => photocraft_vector::feather::grow_margin(feather_sigma(m.feather)),
        _ => 0,
    }
}

/// The layer's mask values without document context (pixel mask with density × vector mask,
/// each blurred by its feather) as a single-channel U16 surface over `canvas`, or
/// `None` when the layer has no enabled vector mask and no feathered pixel mask (use the pixel
/// mask directly). Values outside the computed area are the surface's default.
pub fn combined_mask(layer: &Layer, canvas: Rect) -> Option<Surface> {
    if !layer.vector_mask.as_ref().is_some_and(|v| v.enabled) && !has_feather(layer) {
        return None;
    }
    Some(cache::get_or_build(layer, canvas, false, || build_mask(layer, canvas)))
}

/// Whether a mask over `area` fits the working-set budget in one dense build, exposed for sparse
/// metadata controls. Larger areas are still built, in blocks. This does not allocate mask planes.
pub fn can_build_mask(area: Rect) -> bool {
    let working = u64::from(area.width()).saturating_mul(u64::from(area.height())).saturating_mul(12);
    !area.is_empty() && working <= MAX_MASK_WORKING_BYTES
}

fn build_mask(layer: &Layer, canvas: Rect) -> Surface {
    build_mask_within(layer, canvas, MAX_MASK_WORKING_BYTES)
}

fn build_mask_within(layer: &Layer, canvas: Rect, budget: u64) -> Surface {
    let vm = layer.vector_mask.as_ref().filter(|v| v.enabled);
    let pixel = layer.mask.as_ref().filter(|m| m.enabled);
    let (sv, sp) = (vm.map_or(0.0, |v| feather_sigma(v.feather)), pixel.map_or(0.0, |m| feather_sigma(m.feather)));
    let compiled = vm.map(photocraft_vector::CompiledVectorMask::new);
    // Far outside the path the vector mask is constant.
    let far = Rect::from_xywh(canvas.x0.saturating_sub(1_000_000), canvas.y0.saturating_sub(1_000_000), 1, 1);
    let v_out = compiled.as_ref().map_or(1.0, |vm| vm.render_sequential(far)[0]);
    let p_def = pixel.map_or(1.0, |m| {
        let d = m.surface.default_pixel().first().copied().unwrap_or(1.0);
        1.0 - m.density * (1.0 - d)
    });
    // Where the product can differ from `p_def × v_out`: the path's bounds, plus the pixel
    // mask's painted tiles when the vector mask lets them through outside the path, each grown
    // by its feather.
    let mut area = vm.map_or(Rect::EMPTY, |vm| photocraft_vector::feather::path_area(&vm.path, sv));
    if let Some(m) = pixel
        && v_out > 0.0
    {
        let b = photocraft_vector::feather::grow(m.surface.content_bounds(), sp);
        area = if area.is_empty() {
            b
        } else if b.is_empty() {
            area
        } else {
            area.union(&b)
        };
    }
    let area = area.intersect(&canvas);
    let halo = photocraft_vector::feather::reach(sv).max(photocraft_vector::feather::reach(sp));
    photocraft_rgb8::masks::build_blocks(area, p_def * v_out, budget, halo, |r| mask_values(compiled.as_ref(), pixel, r, sv, sp))
}

/// The combined mask values over `r`: vector-mask coverage and pixel-mask values, each blurred by
/// its feather (continued past `r`'s edges with its edge values), multiplied.
fn mask_values(compiled: Option<&photocraft_vector::CompiledVectorMask>, pixel: Option<&photocraft_doc::LayerMask>, r: Rect, sv: f32, sp: f32) -> Vec<f32> {
    let (w, h) = (r.width() as usize, r.height() as usize);
    // A slot initializer must not enter Rayon: another tile requesting the
    // same mask could be stolen onto its stack and wait for its own build.
    let mut v = match compiled {
        Some(vm) => vm.render_sequential(r),
        None => vec![1.0; w * h],
    };
    gaussian(&mut v, w, h, sv);
    if let Some(m) = pixel {
        let mut pm = Vec::new();
        m.values_into(r, &mut pm);
        gaussian(&mut pm, w, h, sp);
        for (a, b) in v.iter_mut().zip(pm) {
            *a *= b;
        }
    }
    v
}

#[cfg(test)]
mod tests;
