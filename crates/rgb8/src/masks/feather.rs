//! Exterior samples for small feathers on plain pass-through groups.

use photocraft_doc::{FillRule, Layer, Path, PathOp, VectorMask};
use photocraft_geom::Rect;
use photocraft_raster::Surface;

use super::{MAX_MASK_WORKING_BYTES, cache};

/// A path wholly inside the document is constant outside it. A rectangle
/// spanning a whole axis can also use the existing edge continuation along
/// that axis, provided neither end is within the blur's reach.
fn read_area(vm: &VectorMask, canvas: Rect, area: Rect, reach: i32) -> Option<Rect> {
    let [sub] = vm.path.subpaths.as_slice() else { return None };
    if !sub.closed || sub.op != PathOp::Combine || sub.knots.len() < 3 || vm.path.fill_rule != FillRule::NonZero {
        return None;
    }
    for k in &sub.knots {
        let p = k.anchor;
        if !p.x.is_finite() || !p.y.is_finite() || k.in_ctrl != p || k.out_ctrl != p {
            return None;
        }
    }
    let (l, t, r, b) = vm.path.control_bounds()?;
    let axis = |lo: f64, hi: f64, start: i32, end: i32| {
        let (start, end, radius) = (f64::from(start), f64::from(end), f64::from(reach));
        if start < lo && lo < hi && hi < end {
            Some((lo - start < radius, end - hi < radius))
        } else if lo < start - radius && hi > end + radius && crate::rectangles::axis_aligned(sub) {
            Some((false, false))
        } else {
            None
        }
    };
    let (left, right) = axis(l, r, canvas.x0, canvas.x1)?;
    let (top, bottom) = axis(t, b, canvas.y0, canvas.y1)?;
    // One exterior sample suffices: the blur continues that value for
    // its entire reach before the first box pass, including at corners.
    let read = Rect::new(
        area.x0.checked_sub(i32::from(left))?,
        area.y0.checked_sub(i32::from(top))?,
        area.x1.checked_add(i32::from(right))?,
        area.y1.checked_add(i32::from(bottom))?,
    );
    (read != area).then_some(read)
}

/// A single document-wide decision. The vector backend supplies geometry
/// and blur operations, so the mask cache stays independent of that backend.
pub struct GroupFeather<'a> {
    layer: &'a Layer,
    vm: &'a VectorMask,
    canvas: Rect,
    area: Rect,
    read: Rect,
    reach: i32,
    sigma: f32,
}

impl<'a> GroupFeather<'a> {
    pub fn new(
        layer: &'a Layer,
        canvas: Rect,
        native_rgb8: bool,
        feather_sigma: fn(f32) -> f32,
        reach: fn(f32) -> usize,
        path_area: fn(&Path, f32) -> Rect,
    ) -> Option<Self> {
        let vm = crate::rectangles::plain_group(layer, native_rgb8)?;
        // Only a one-pixel feather has been verified for these edges.
        if vm.feather != 1.0 || canvas.is_empty() {
            return None;
        }
        let sigma = feather_sigma(vm.feather);
        let halo = reach(sigma);
        let area = path_area(&vm.path, sigma).intersect(&canvas);
        let reach = i32::try_from(halo).ok()?;
        let read = read_area(vm, canvas, area, reach)?;
        let raster = Rect::from_xywh(area.x0, area.y0, read.width(), read.height());
        (!area.is_empty() && raster.size() == read.size() && fits(read, halo)).then_some(Self { layer, vm, canvas, area, read, reach, sigma })
    }

    /// Use sequential coverage: a Rayon tile can be waiting for this cache slot.
    pub fn surface<C>(self, compile: fn(&VectorMask) -> C, render: fn(&C, Rect) -> Vec<f32>, gaussian: fn(&mut [f32], usize, usize, f32)) -> Surface {
        let Self { layer, vm, canvas, area, read, reach, sigma } = self;
        // The document-specific cache also holds hard rectangles. Their zero
        // feather distinguishes them, and a general mask uses a separate key.
        cache::get_or_build(layer, canvas, true, || {
            // With a nonempty path at full density the exterior is constant.
            let outside = if vm.path.inverted { 1.0 } else { 0.0 };
            let inner = Rect::new(
                if read.x0 < area.x0 { area.x0.saturating_add(reach) } else { area.x0 },
                if read.y0 < area.y0 { area.y0.saturating_add(reach) } else { area.y0 },
                if read.x1 > area.x1 { area.x1.saturating_sub(reach) } else { area.x1 },
                if read.y1 > area.y1 { area.y1.saturating_sub(reach) } else { area.y1 },
            );
            // Only a rectangle close to all four edges with an ordinary
            // interior can repay a short-plane blur. Everything else keeps
            // the exact original stages, including their prefix trimming.
            let short = read.x0 < area.x0
                && read.x1 > area.x1
                && read.y0 < area.y0
                && read.y1 > area.y1
                && !inner.is_empty()
                && area.contains_rect(&inner)
                && matches!(vm.path.subpaths.as_slice(), [sub] if crate::rectangles::axis_aligned(sub));
            // For a single leading edge, the corrected band and its halo
            // are a prefix. Omit the unused tail without moving either origin.
            let mut read = read;
            if read.width() == area.width() && read.y1 == area.y1 {
                read.y1 = read.y1.min(inner.y0.saturating_add(reach));
            } else if read.height() == area.height() && read.x1 == area.x1 {
                read.x1 = read.x1.min(inner.x0.saturating_add(reach));
            }
            let core = area.intersect(&read);
            // Request the expanded storage at the original scanline origin.
            // Shift the core in place so a left border can't change coverage.
            let raster = Rect::from_xywh(area.x0, area.y0, read.width(), read.height());
            let compiled = compile(vm);
            let mut values = render(&compiled, raster);
            let (w, h) = (core.width() as usize, core.height() as usize);
            let (stride, rows) = (read.width() as usize, read.height() as usize);
            let left = area.x0.abs_diff(read.x0) as usize;
            let top = area.y0.abs_diff(read.y0) as usize;
            let offset = top * stride + left;
            for row in (0..h).rev() {
                let start = row * stride + offset;
                values.copy_within(row * stride..row * stride + w, start);
                values[start - left..start].fill(outside);
                values[start + w..(row + top + 1) * stride].fill(outside);
            }
            values[..top * stride].fill(outside);
            values[(top + h) * stride..].fill(outside);
            blur(values.as_mut_slice(), stride, rows, reach as usize, sigma, short, gaussian);
            let mut surface = Surface::with_default(cache::FORMAT, &[outside]);
            write_crop(&mut surface, &mut values, read, core);
            drop(values);

            // A sliding f32 sum can retain a rounding residue beyond the
            // filter's reach. Preserve the ordinary build there, including
            // its exact scanline origin and accumulation order. The padded
            // plane fit in one block, so the ordinary build does too.
            if !inner.is_empty() {
                let mut ordinary = render(&compiled, area);
                blur(&mut ordinary, area.width() as usize, area.height() as usize, reach as usize, sigma, short, gaussian);
                write_crop(&mut surface, &mut ordinary, area, inner);
            }
            surface
        })
    }
}

/// Bit-identical rows, not merely geometrically equal ones.
fn identical(a: &[f32], b: &[f32]) -> bool {
    a.len() == b.len() && a.iter().zip(b).all(|(x, y)| x.to_bits() == y.to_bits())
}

/// Blur one plane in place. For an eligible four-edge case, first try the
/// same blur on a shorter copy that omits a provably flat run of rows:
/// `blur_line` advances its sliding sum by `above - leaving`, exactly `+0.0`
/// across a constant run, and `below` takes that same value, so every box
/// pass keeps its state; `reach + 1` guard rows on each side put the whole
/// joined window in the flat run. The horizontal pass, transpose and reverse
/// are unchanged: rows are independent, and the plane keeps its width and its
/// first and last rows. A short copy is used only when it is at most half the
/// original height, so the short plane plus its transpose fits within the
/// original plane's own blur budget. Any failed proof blurs the original
/// plane verbatim, with no second rasterization.
fn blur(values: &mut [f32], w: usize, h: usize, reach: usize, sigma: f32, short: bool, gaussian: fn(&mut [f32], usize, usize, f32)) {
    let guard = reach.saturating_add(1);
    if !short || w == 0 || h < guard.saturating_mul(2).saturating_add(1) {
        gaussian(values, w, h, sigma);
        return;
    }
    let row = |i: usize| &values[i * w..(i + 1) * w];
    let mut best = (0usize, 0usize);
    let mut start = 0;
    for i in 1..h {
        if !identical(row(i), row(i - 1)) {
            if i - start > best.1 - best.0 {
                best = (start, i);
            }
            start = i;
        }
    }
    if h - start > best.1 - best.0 {
        best = (start, h);
    }
    let (keep, tail) = (best.0.saturating_add(guard), best.1.saturating_sub(guard));
    if keep == 0 || keep >= tail {
        gaussian(values, w, h, sigma);
        return;
    }
    let removed = tail - keep;
    let kept = h - removed;
    if kept > h / 2 {
        gaussian(values, w, h, sigma);
        return;
    }
    let mut plane = Vec::new();
    if plane.try_reserve_exact(w.saturating_mul(kept)).is_err() {
        gaussian(values, w, h, sigma);
        return;
    }
    plane.extend_from_slice(&values[..keep * w]);
    plane.extend_from_slice(&values[tail * w..]);
    gaussian(&mut plane, w, kept, sigma);
    // The blurred flat run must still be bit-identical at the join.
    if !identical(&plane[(keep - 1) * w..keep * w], &plane[keep * w..(keep + 1) * w]) {
        drop(plane);
        gaussian(values, w, h, sigma);
        return;
    }
    values[..keep * w].copy_from_slice(&plane[..keep * w]);
    values[(keep + removed) * w..].copy_from_slice(&plane[keep * w..]);
    for row in (keep..keep + removed).rev() {
        values.copy_within((keep - 1) * w..keep * w, row * w);
    }
}

/// Compact towards the front before writing directly into the final U16 tiles.
fn write_crop(surface: &mut Surface, values: &mut [f32], from: Rect, to: Rect) {
    let (stride, width) = (from.width() as usize, to.width() as usize);
    let offset = from.y0.abs_diff(to.y0) as usize * stride + from.x0.abs_diff(to.x0) as usize;
    for row in 0..to.height() as usize {
        let start = row * stride + offset;
        values.copy_within(start..start + width, row * width);
    }
    surface.write_region(to, &values[..width * to.height() as usize]);
}

/// Charge the expanded plane, its transpose and the original mask budget's
/// third plane. The blur also reserves two lines in each direction for up
/// to 16 workers, which can dominate a very thin document. Fall back as a
/// whole to the ordinary block builder when that working set won't fit.
fn fits(read: Rect, halo: usize) -> bool {
    let (w, h) = (u64::from(read.width()), u64::from(read.height()));
    let planes = w.saturating_mul(h).saturating_mul(3);
    let lines = (w + h).saturating_add((halo as u64).saturating_mul(4)).saturating_mul(2 * 16);
    planes.saturating_add(lines) <= MAX_MASK_WORKING_BYTES / size_of::<f32>() as u64
}
