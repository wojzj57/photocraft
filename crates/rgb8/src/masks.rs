//! Sampling at document coordinates, before any GPU upload conversions.

use photocraft_geom::Rect;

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
