//! Byte coverage for simple, hard pass-through group masks. This is an empirical
//! approximation for this case only. Keep the document path at its original precision.

use crate::masks::cache;
use photocraft_color::{ColorMode, SampleType};
use photocraft_doc::{Document, FillRule, Layer, LayerContent, Path, PathOp, Subpath, VectorMask};
use photocraft_geom::{Rect, TILE_SIZE};
use photocraft_raster::Surface;

/// Check the layer and its context. Path validation belongs in the geometry cache.
pub fn candidate(layer: &Layer, native_rgb8: bool, clipped_above: bool) -> Option<&VectorMask> {
    hard_group(layer, native_rgb8).filter(|_| !clipped_above)
}

fn hard_group(layer: &Layer, native_rgb8: bool) -> Option<&VectorMask> {
    plain_group(layer, native_rgb8).filter(|vm| vm.feather == 0.0)
}

pub(crate) fn plain_group(layer: &Layer, native_rgb8: bool) -> Option<&VectorMask> {
    let vm = layer.vector_mask.as_ref()?;
    let LayerContent::Group(group) = &layer.content else { return None };
    (native_rgb8
        && vm.enabled
        && vm.density == 1.0
        && layer.blend == photocraft_color::BlendMode::PassThrough
        && layer.opacity == 1.0
        && layer.fill_opacity == 1.0
        && !layer.clipped
        && layer.mask.is_none()
        && layer.frame.is_none()
        && group.artboard.is_none()
        && group.frame_stroke.is_none()
        && layer.effects.items.is_empty()
        && layer.excluded_channels == 0
        && layer.advanced.is_default()
        && layer.blend_if.is_default())
    .then_some(vm)
}

/// Keep the path proof separate from the sampler. A clipping base always
/// uses general coverage, which may or may not equal an exact mask byte.
pub struct GroupMask {
    pub values: Option<Vec<f32>>,
    pub hard_rectangle: bool,
}

pub fn sample_group<R: std::borrow::Borrow<Rectangles>>(
    layer: &Layer,
    native_rgb8: bool,
    clipped_above: bool,
    rect: Rect,
    geometry: impl FnOnce(&VectorMask) -> Option<R>,
    general: impl Fn(Rect) -> Option<Vec<f32>>,
) -> GroupMask {
    let geometry = hard_group(layer, native_rgb8).and_then(geometry);
    let values = match &geometry {
        Some(rs) if !clipped_above => Some(rs.borrow().render(rect)),
        Some(_) => clipped_values(rect, general),
        None => general(rect),
    };
    GroupMask { values, hard_rectangle: geometry.is_some() }
}

/// The general rasterizer sums f32 edge contributions from the left of each
/// scanline. A crop can lose a preceding edge's residue and turn a near byte
/// into an exact one. Use the document tile's origin, then keep only the crop.
fn clipped_values(rect: Rect, general: impl Fn(Rect) -> Option<Vec<f32>>) -> Option<Vec<f32>> {
    if rect.is_empty() || (rect.x0.rem_euclid(TILE_SIZE) == 0 && rect.width() <= TILE_SIZE as u32) {
        return general(rect);
    }
    let stride = rect.width() as usize;
    let mut out = photocraft_raster::scratch::take_exact(stride * rect.height() as usize, 0.0);
    for tile in rect.tiles() {
        let grid = tile.rect();
        let part = rect.intersect(&grid);
        let src = Rect::new(grid.x0, part.y0, part.x1, part.y1);
        let values = general(src)?;
        let skip = part.x0.abs_diff(src.x0) as usize;
        let dst = part.y0.abs_diff(rect.y0) as usize * stride + part.x0.abs_diff(rect.x0) as usize;
        let width = part.width() as usize;
        for (row, samples) in values.chunks_exact(src.width() as usize).enumerate() {
            let start = dst + row * stride;
            out[start..start + width].copy_from_slice(&samples[skip..skip + width]);
        }
        photocraft_raster::scratch::give(values);
    }
    Some(out)
}

/// Clipping runs follow the base in its own sibling list, even inside a group.
/// A hidden first sibling still belongs to the run.
pub fn clipped_above(doc: &Document, layer: &Layer) -> Option<bool> {
    let mut next = doc.path_of(layer.id)?;
    *next.last_mut()? += 1;
    Some(doc.layer_at(&next).is_some_and(|l| l.clipped))
}

/// Check the entire path only once per build, never for every CPU tile.
pub fn for_group(doc: &Document, layer: &Layer, clipped_above: bool) -> Option<Rectangles> {
    let vm = candidate(layer, doc.mode == ColorMode::Rgb && doc.depth == SampleType::U8, clipped_above)?;
    Rectangles::new(&vm.path)
}

/// Select coverage on the original document and layer, before isolating,
/// simplifying or baking the group.
pub fn group_mask_in(doc: &Document, layer: &Layer, clipped_above: bool, path_area: fn(&Path, f32) -> Rect) -> Option<Surface> {
    let rects = for_group(doc, layer, clipped_above)?;
    let vm = layer.vector_mask.as_ref()?;
    let canvas = doc.bounds();
    Some(cache::get_or_build(layer, canvas, true, || rects.surface(path_area(&vm.path, 0.0).intersect(&canvas), crate::masks::MAX_MASK_WORKING_BYTES)))
}

const X: i64 = 17;
const Y: i64 = 15;

/// One axis of a rectangle, in absolute grid cells.
struct Span {
    start: i64,
    end: i64,
}

impl Span {
    fn new(lo: f64, hi: f64, cells: i64) -> Self {
        // Round to five fractional bits of a cell, then to the nearest cell,
        // ties up. Split at floor so even negative coordinates have positive phase.
        let edge = |p: f64| {
            let pixel = p.floor();
            pixel as i64 * cells + ((p - pixel) * cells as f64 + 33.0 / 64.0).floor() as i64
        };
        Self { start: edge(lo), end: edge(hi) }
    }

    fn overlap(&self, pixel: i32, cells: i64) -> i64 {
        let start = i64::from(pixel) * cells;
        (self.end.min(start + cells) - self.start.max(start)).max(0)
    }
}

pub(crate) fn axis_aligned(sub: &Subpath) -> bool {
    let [a, b, c, d] = sub.knots.as_slice() else { return false };
    let (a, b, c, d) = (a.anchor, b.anchor, c.anchor, d.anchor);
    let horizontal = a.y == b.y && b.x == c.x && c.y == d.y && d.x == a.x;
    let vertical = a.x == b.x && b.y == c.y && c.x == d.x && d.y == a.y;
    horizontal || vertical
}

struct Rectangle {
    pixels: Rect,
    x: Span,
    y: Span,
}

impl Rectangle {
    fn new(sub: &Subpath) -> Option<Self> {
        let [a, _, c, _] = sub.knots.as_slice() else { return None };
        if !sub.closed || sub.op != PathOp::Combine || !axis_aligned(sub) {
            return None;
        }
        // Use the interactive shape coordinate limit. A linked knot can still
        // have both handles retracted.
        let safe = |c: f64| c.abs() <= 1_000_000.0;
        for k in &sub.knots {
            let p = k.anchor;
            if !safe(p.x) || !safe(p.y) || k.in_ctrl != p || k.out_ctrl != p {
                return None;
            }
        }
        let (a, c) = (a.anchor, c.anchor);
        let (l, t, r, b) = (a.x.min(c.x), a.y.min(c.y), a.x.max(c.x), a.y.max(c.y));
        let pixels = Rect::new(l.floor() as i32, t.floor() as i32, r.ceil() as i32, b.ceil() as i32);
        // Require distinct edge pixels on each axis, before quantizing or clipping.
        if pixels.width() < 2 || pixels.height() < 2 {
            return None;
        }
        let (x, y) = (Span::new(l, r, X), Span::new(t, b, Y));
        (x.start < x.end && y.start < y.end).then_some(Self { pixels, x, y })
    }
}

pub struct Rectangles(Vec<Rectangle>);

impl Rectangles {
    pub fn new(path: &Path) -> Option<Self> {
        // Cap the pairwise separation proof at 2016 comparisons per compilation.
        if path.inverted || path.fill_rule != FillRule::NonZero || !(1..=64).contains(&path.subpaths.len()) {
            return None;
        }
        let mut rectangles = Vec::<Rectangle>::with_capacity(path.subpaths.len());
        for sub in &path.subpaths {
            let rect = Rectangle::new(sub)?;
            if rectangles.iter().any(|other| !other.pixels.intersect(&rect.pixels).is_empty()) {
                return None;
            }
            rectangles.push(rect);
        }
        Some(Self(rectangles))
    }

    /// Build a hard mask in the same windows as the general rasterizer.
    pub fn surface(&self, area: Rect, budget: u64) -> Surface {
        crate::masks::build_blocks(area, 0.0, budget, 0, |rect| self.render(rect))
    }

    pub fn render(&self, area: Rect) -> Vec<f32> {
        let width = area.width() as usize;
        let mut values = vec![0.0; width * area.height() as usize];
        for r in &self.0 {
            let part = r.pixels.intersect(&area);
            for y in part.y0..part.y1 {
                let rows = r.y.overlap(y, Y);
                let offset = y.abs_diff(area.y0) as usize * width;
                for x in part.x0..part.x1 {
                    let alpha = r.x.overlap(x, X) * rows;
                    values[offset + x.abs_diff(area.x0) as usize] = alpha as f32 / 255.0;
                }
            }
        }
        values
    }
}
