//! Decide where the compositor can round a step to RGB8. This pass reads coverage,
//! never the accumulated colour. Both backends use the original stack, including
//! the parts hidden behind checkpoints, on bounded document rectangles.

use crate::rectangles::GroupMask;
use photocraft_color::{BlendMode, ColorMode, PixelFormat, SampleType};
use photocraft_doc::{Fill, Layer, LayerContent};
use photocraft_geom::Rect;
use photocraft_raster::Surface;
use std::{borrow::Cow, rc::Rc};

/// Geometry supplied by the rendering backend. A vector mask must be sampled
/// before texture conversion, at the same precision as the forward group mix.
pub struct Inputs<'a> {
    pub canvas: Rect,
    pub angle: f32,
    pub curve: fn(&[photocraft_doc::adjust::CurvePoint], &[bool]) -> Vec<f32>,
    pub mask: &'a dyn Fn(&Layer, Rect) -> Option<Vec<f32>>,
    pub group_mask: &'a dyn Fn(&Layer, Rect, bool) -> GroupMask,
    /// Effect shape, or the unmasked stroke of a direct zero-Fill clip without effects.
    pub shape: &'a dyn Fn(&Layer, Rect) -> Vec<f32>,
    pub reach: &'a dyn Fn(&Layer) -> Option<Rect>,
    pub margin: fn(&Layer) -> i32,
    pub source: fn(&Layer) -> Cow<'_, Layer>,
    pub shapeless: fn(&Layer) -> bool,
    pub stroke: &'a dyn Fn(&Layer) -> Option<Surface>,
}

/// One invocation on one bounded output tile. A nested shape tile may be
/// requested by several displaced or blurred ancestors, but is read once.
struct Work<'a> {
    inputs: &'a Inputs<'a>,
    window: Rect,
    shapes: &'a std::cell::RefCell<std::collections::HashMap<(*const Layer, Rect), Step>>,
}

impl<'a> std::ops::Deref for Work<'a> {
    type Target = Inputs<'a>;
    fn deref(&self) -> &Self::Target {
        self.inputs
    }
}

fn recycle_mask(m: Option<Vec<f32>>) {
    if let Some(v) = m {
        photocraft_raster::scratch::give(v);
    }
}

pub fn has_effects(layer: &Layer) -> bool {
    layer.effects.enabled && layer.effects.items.iter().any(photocraft_doc::Effect::enabled)
}

/// Base and following clipped layers, shared by the forward draw and reverse dependency pass.
/// An orphan clipped layer forms a group of its own.
pub fn clipping_groups(layers: &[Layer]) -> impl Iterator<Item = (usize, usize)> + '_ {
    let mut end = 0;
    std::iter::from_fn(move || {
        let start = end;
        let base = layers.get(start)?;
        end += 1;
        while !base.clipped && end < layers.len() && layers[end].clipped {
            end += 1;
        }
        Some((start, end))
    })
}

/// Per-layer "unsafe tail": pixels where a later compositing step that is not a qualifying byte
/// layer (and not inert) may consume the backdrop, so the byte path must leave them to the float
/// path.
#[derive(Clone)]
enum ByteTail {
    /// No byte path in this context (atop pass, isolated group content, effects, ...).
    Disabled,
    /// Nothing after the layer consumes the backdrop outside the byte model.
    Safe,
    /// Row-major over `rect`: true where a later non-byte step may depend on the backdrop.
    Mask(Rc<Vec<bool>>, Rect),
}

impl ByteTail {
    /// Keep the outer and all later dependencies when adding a nearer one.
    fn including(self, active: Active, rect: Rect) -> Self {
        match (self, active) {
            (Self::Disabled, _) | (_, Active::All) => Self::Disabled,
            (tail, Active::None) => tail,
            (tail, Active::Mask(mut m)) => {
                if let Self::Mask(later, r) = &tail {
                    if *r != rect || later.len() != m.len() {
                        return Self::Disabled;
                    }
                    let mut changed = false;
                    for (a, &b) in m.iter_mut().zip(later.iter()) {
                        changed |= *a && !b;
                        *a |= b;
                    }
                    if !changed {
                        return tail;
                    }
                } else if !m.iter().any(|&v| v) {
                    return tail;
                }
                if m.iter().all(|&v| v) { Self::Disabled } else { Self::Mask(Rc::new(m), rect) }
            }
        }
    }
}

/// Static qualification of a layer for the RGB8 byte path.
#[derive(Clone, Copy)]
pub struct Plan {
    pub opacity: f32,
    pub opacity_byte: u8,
    pub mode: BlendMode,
    /// Whether the layer has an enabled user pixel mask (coverage from a mask byte, not only
    /// from source alpha).
    pub masked: bool,
}

impl Plan {
    fn needs_opaque_source(self) -> bool {
        self.mode == BlendMode::Normal && !self.masked && self.opacity_byte == 255
    }
}

/// Whether `layer` could take the RGB8 byte path in some context (no clipping, ancestor, backdrop
/// or tail checks): guarantees only, used to spot prefix-cache entries whose composite may depend
/// on the layers above them.
pub fn qualifies_static(layer: &Layer, depth: SampleType, mode: ColorMode) -> bool {
    if depth != SampleType::U8 || mode != ColorMode::Rgb || !layer.visible {
        return false;
    }
    // Full Fill; default blending options; no effects, channel restrictions, Blend If, frame or
    // video; no vector mask (its coverage is not a stored mask byte).
    if layer.fill_opacity != 1.0 {
        return false;
    }
    if !layer.advanced.is_default() || !layer.blend_if.is_default() || layer.excluded_channels != 0 {
        return false;
    }
    if layer.frame.is_some() || layer.video.is_some() || has_effects(layer) {
        return false;
    }
    if layer.vector_mask.is_some() {
        return false;
    }
    // A user pixel mask: full density, no feather, stored as an 8-bit grey surface.
    if let Some(m) = &layer.mask
        && m.enabled
        && (m.density != 1.0 || m.feather != 0.0 || m.surface.format() != PixelFormat::GRAY8)
    {
        return false;
    }
    if !matches!(layer.blend, BlendMode::Normal | BlendMode::SoftLight | BlendMode::Overlay | BlendMode::Exclusion) {
        return false;
    }
    // Only a raster or final smart-object display surface read directly as RGBA8.
    let Some(surf) = rgb8_surface(layer) else {
        return false;
    };
    if surf.format() != PixelFormat::RGBA8 {
        return false;
    }
    byte_of(layer.opacity).is_some()
}

pub fn plan(layer: &Layer) -> Option<Plan> {
    // Only the final blend of the base can use bytes. The float atop steps
    // protect their intersection with it in pixel_dependency.
    if layer.clipped {
        return None;
    }
    if !qualifies_static(layer, SampleType::U8, ColorMode::Rgb) {
        return None;
    }
    let opacity = layer.opacity;
    let opacity_byte = (opacity * 255.0 + 0.5).floor() as u8;
    let masked = layer.mask.as_ref().is_some_and(|m| m.enabled);
    Some(Plan { opacity, opacity_byte, mode: layer.blend, masked })
}

fn rgb8_surface(layer: &Layer) -> Option<&Surface> {
    match &layer.content {
        LayerContent::Raster(s) => Some(s),
        LayerContent::Smart(so)
            if so.stack_mode.is_none() && so.warp.is_none() && so.perspective.is_none() && so.vector_preview.is_none() =>
        {
            // U's SmartObject has no svgz_as_vector flag. Its SmartSource is the only
            // existing signal for an embedded compressed-vector placement, so a .svgz
            // source cannot be proven to be a final RGBA8 display result: fall back to
            // the generic float path for CPU, GPU, prefix cache and preview alike.
            if matches!(&so.source, photocraft_doc::SmartSource::Embedded { file_name, .. }
                if file_name.to_ascii_lowercase().ends_with(".svgz")) {
                return None;
            }
            // The engine publishes the final, mask-mixed appearance in cache. No source
            // decoding, placement or intermediate filter stage is used by Layer::surface.
            // Restrict filtered objects to Normal with no explicit resampling or soft mask.
            if (!so.smart_filters.is_empty() || so.filter_mask.is_some())
                && (layer.blend != BlendMode::Normal
                    || so.interpolation.is_some()
                    || !so.filters_enabled
                    || !so.smart_filters.iter().any(|f| f.visible)
                    || so.filter_mask.as_ref().is_some_and(|m| !m.enabled || m.density != 1.0 || m.feather != 0.0 || m.surface.format() != PixelFormat::GRAY8))
            {
                return None;
            }
            so.cache.as_ref()
        }
        _ => None,
    }
}

/// The byte value `v` holds exactly, if it is `k / 255` for a whole `k` in `0..=255`.
#[inline]
pub fn byte_of(v: f32) -> Option<u8> {
    let k = (v * 255.0 + 0.5).floor();
    if k.is_finite() && (0.0..=255.0).contains(&k) {
        let k = k as u8;
        (f32::from(k) / 255.0 == v).then_some(k)
    } else {
        None
    }
}

/// The draw and its predecessors must agree on fallback for the masked source alpha.
pub fn byte_alpha(a: f32, mask: Option<f32>, plan: Plan) -> Option<u8> {
    if a.is_nan() || a <= 0.0 {
        return None;
    }
    let alpha_byte = byte_of(a)?;
    // Narrowing: a Normal layer at full opacity without a user mask whose coverage is only a
    // partially transparent source pixel stays on the float path. That combination is outside
    // the measured set, and the effects path composites layer content in float; keeping it float
    // preserves the existing emboss invariant between plain and effect-bearing layers.
    if plan.needs_opaque_source() && alpha_byte != 255 {
        return None;
    }
    if let Some(m) = mask {
        let m_byte = byte_of(m)?;
        // Source alpha and user mask: at most one of them partial.
        if m_byte != 0 && m_byte != 255 && a != m {
            return None;
        }
    }
    Some(alpha_byte)
}

// ---- Tail analysis: which pixels may a later non-byte layer consume? ----

#[derive(Clone)]
enum Active {
    None,
    All,
    Mask(Vec<bool>),
}

impl Active {
    fn contains(&self, i: usize) -> bool {
        match self {
            Self::None => false,
            Self::All => true,
            Self::Mask(pixels) => pixels[i],
        }
    }

    fn union(self, other: Self) -> Self {
        match (self, other) {
            (Self::All, _) | (_, Self::All) => Self::All,
            (Self::None, a) | (a, Self::None) => a,
            (Self::Mask(mut a), Self::Mask(b)) => {
                for (x, y) in a.iter_mut().zip(b) {
                    *x |= y;
                }
                Self::Mask(a)
            }
        }
    }

    /// Intersect in place, keeping fractional coverage on both sides of a group mix.
    fn except(self, mask: &[f32], endpoint: f32) -> Self {
        match self {
            Self::None => Self::None,
            Self::All => Self::Mask(mask.iter().map(|&k| k != endpoint).collect()),
            Self::Mask(mut pixels) => {
                for (p, &k) in pixels.iter_mut().zip(mask) {
                    *p &= k != endpoint;
                }
                Self::Mask(pixels)
            }
        }
    }
}

#[derive(Clone, Copy, PartialEq)]
enum Need {
    /// Later consumers that can fall back to float.
    Float,
    /// A fractional byte mask permits only the existing raster-only byte chain.
    FractionalMix,
    /// All contributors to content mixed as a unit.
    Coverage,
    /// Direct clips that could alter a cached replacement before its final blend.
    ReplacementClip,
    /// Alpha an isolated stack can produce on transparency.
    Shape,
}

/// Per-group unsafe-tail states for `layers` over `rect`, in the compositing loop's grouping.
fn stack_tails(layers: &[Layer], rect: Rect, cx: &Work, outer: ByteTail) -> Vec<ByteTail> {
    let ranges: Vec<_> = clipping_groups(layers).collect();
    let mut tail = outer;
    let mut tails = vec![ByteTail::Disabled; ranges.len()];
    for (g, &(i, j)) in ranges.iter().enumerate().rev() {
        if matches!(tail, ByteTail::Disabled) {
            break;
        }
        let base = &layers[i];
        let clipped = &layers[i + 1..j];
        if !base.clipped && (!clipped.iter().any(|c| c.visible) || base.is_group()) {
            tails[g] = tail.clone();
        } else if let Some(p) = plan(base) {
            // A clip only protects its intersection with the base. A filtered
            // base can still need stronger protection for its predecessors.
            tail = tail.including(pixel_dependency(base, clipped, rect, cx, Some(p)), rect);
            tails[g] = tail.clone();
            if !filtered_cache(base) {
                continue;
            }
        }
        if g > 0 && base.visible {
            tail = tail.including(group_active(base, clipped, rect, cx, Need::Float), rect);
        }
    }
    tails
}

/// Union the support of the visible children that meet this dependency.
fn stack_active(layers: &[Layer], rect: Rect, cx: &Work, need: Need) -> Active {
    let mut acc = Active::None;
    for (i, j) in clipping_groups(layers) {
        let base = &layers[i];
        if base.visible {
            acc = acc.union(group_active(base, &layers[i + 1..j], rect, cx, need));
            if matches!(acc, Active::All) {
                break;
            }
        }
    }
    acc
}

/// A clip over a pass-through group adds the difference of two isolated
/// projections. It can read the group only where both projections have ink.
fn group_clips(base: &Layer, clipped: &[Layer], rect: Rect, cx: &Work, group: Option<&GroupMask>) -> Active {
    let clip = stack_active(clipped, rect, cx, Need::Coverage);
    if matches!(clip, Active::None) {
        return clip;
    }
    // For a hard rectangle the isolated copy reads the same tile as the
    // mix. Resampling from a crop can turn a zero into a tiny positive.
    let shape = if let Some(GroupMask { hard_rectangle: true, values: Some(mask) }) = group
        && let Some(children) = base.children()
    {
        stack_active(children, rect, cx, Need::Shape).except(mask, 0.0)
    } else {
        shape_support(base, base, rect, cx)
    };
    match (clip, shape) {
        (Active::None, _) | (_, Active::None) => Active::None,
        (Active::All, a) | (a, Active::All) => a,
        (Active::Mask(mut a), Active::Mask(b)) => {
            for (x, y) in a.iter_mut().zip(b) {
                *x &= y;
            }
            Active::Mask(a)
        }
    }
}

/// An adjustment in isolated content only changes existing pixels. In a
/// pass-through stack it can instead read and quantize the outer backdrop.
pub fn passes_through(base: &Layer, clipped: &[Layer], blend_if: bool) -> bool {
    base.frame.is_none()
        && base.blend == BlendMode::PassThrough
        && base.fill_opacity >= 1.0
        && !has_effects(base)
        && !blend_if
        && !(clipped.iter().any(|l| l.visible)
            && base.children().is_some_and(|children| children.iter().any(|c| c.visible && matches!(c.content, LayerContent::Adjustment(_)))))
}

/// The map frame can move across a hole. Only coverage that survives a
/// completely transparent source is allowed to protect that whole frame.
fn paints_zero(contour: &photocraft_doc::Contour, cx: &Work) -> bool {
    match contour {
        photocraft_doc::Contour::Linear => false,
        photocraft_doc::Contour::Custom { points, corners, .. } => (cx.curve)(points, corners).first().is_some_and(|&v| v > 0.0),
    }
}

/// Map extents cap allocations, not the displacement of a shadow inside a
/// map. Keep its shift separate from the support of its spread and blur.
fn footprints(base: &Layer, cx: &Work) -> Option<Vec<(i32, i32, i32)>> {
    use photocraft_doc::{BevelStyle, Effect, StrokePosition};
    let mut centered = 0;
    let mut shifts = Vec::new();
    let radius = |s: f32| {
        if s == 0.0 {
            Some(0)
        } else if s.is_finite() && s > 0.0 {
            Some((s.ceil() as i32).saturating_add(2))
        } else {
            None
        }
    };
    for effect in base.effects.items.iter().filter(|e| e.enabled()) {
        let r = match effect {
            Effect::DropShadow(s) => {
                if paints_zero(&s.contour, cx) || !s.distance.is_finite() {
                    return None;
                }
                let a = if s.use_global_light { cx.angle } else { s.angle }.to_radians();
                let dx = (-a.cos() * s.distance).round() as i32;
                let dy = (a.sin() * s.distance).round() as i32;
                // Match effects::spread_split. With no dilation and a one-tap
                // tent, aa_shift is also zero. Only the integer translation
                // can move ink, even when the effect map grows across a gap.
                let dilation = (s.size * s.spread).round();
                let width = s.size * (1.0 - s.spread);
                let support = radius(s.size)?;
                shifts.push((dx, dy, if dilation == 0.0 && width <= 1.0 { 0 } else { support }));
                0
            }
            Effect::OuterGlow(g) => {
                if paints_zero(&g.contour, cx) {
                    return None;
                }
                radius(g.size)?
            }
            Effect::Stroke(s) if s.position != StrokePosition::Inside => radius(s.size)?,
            Effect::BevelEmboss(b) if b.style != BevelStyle::InnerBevel => radius(b.size + b.soften)?,
            _ => 0,
        };
        centered = centered.max(r);
    }
    shifts.push((0, 0, centered));
    Some(shifts)
}

/// Query only the shape windows present in the actual map. Their grid is
/// independent of the caller's tile, clip and all ancestor effects.
fn source_window(rect: Rect, canvas: Rect, bounds: Rect, margin: i32) -> Rect {
    rect.inflate(margin).intersect(&canvas).intersect(&bounds)
}

#[test]
fn nested_effect_queries_keep_off_canvas_sources_without_accumulating_aprons() {
    let canvas = Rect::new(0, 0, 1, 1);
    let margin = 514;
    let mut window = canvas;
    for _ in 0..32 {
        window = source_window(window, canvas.inflate(margin), canvas.inflate(32 * margin), margin);
        assert!(canvas.inflate(margin).contains_rect(&window));
        assert!(window.contains(1 - margin, 0));
    }
}

/// Read only the source shape, before any effects are applied.
fn shape_support(base: &Layer, source: &Layer, rect: Rect, cx: &Work) -> Active {
    match &base.content {
        LayerContent::Group(g) => {
            let children = mask_active(source, rect, cx, stack_active(&g.children, rect, cx, Need::Shape));
            if let Some(stroke) = (cx.stroke)(source) {
                let mut row = vec![[0.0; 4]; rect.width() as usize];
                let mut pixels = Vec::new();
                for y in rect.y0..rect.y1 {
                    stroke.read_rgba_into(Rect::new(rect.x0, y, rect.x1, y + 1), &mut row);
                    for p in &row {
                        pixels.push(p[3] > 0.0 || children.contains(pixels.len()));
                    }
                }
                Active::Mask(pixels)
            } else {
                children
            }
        }
        _ if source.surface().is_some() && !matches!(source.content, LayerContent::Shape(_)) => pixel_active(source, rect, cx, None, Active::None),
        _ => Active::Mask((cx.shape)(source, rect).into_iter().map(|a| a > 0.0).collect()),
    }
}

/// Cache only masks of the original document nodes, never colours or
/// addresses of temporary layers used to hide an effect mask.
fn shape_tile(base: &Layer, r: Rect, cx: &Work) -> Step {
    let key = (std::ptr::from_ref(base), r);
    if let Some(v) = cx.shapes.borrow().get(&key) {
        return v.clone();
    }
    let source = (cx.source)(base);
    let step = match shape_support(base, &source, r, cx) {
        Active::None => Step::Disabled,
        Active::All => Step::Safe,
        Active::Mask(mask) => {
            let mut bits = vec![0; mask.len().div_ceil(64)];
            let mut count = 0;
            for (i, active) in mask.into_iter().enumerate() {
                if active {
                    bits[i / 64] |= 1u64 << (i % 64);
                    count += 1;
                }
            }
            Step::packed(bits, count, r)
        }
    };
    cx.shapes.borrow_mut().insert(key, step.clone());
    step
}

fn effect_active(base: &Layer, rect: Rect, cx: &Work) -> Active {
    let Some(reach) = (cx.reach)(base) else { return Active::All };
    let margin = (cx.margin)(base);
    let frame = reach.intersect(&cx.canvas.inflate(margin));
    let bounds = reach.inflate(-margin);
    let Some(footprints) = footprints(base, cx) else {
        if frame.contains_rect(&rect) {
            return Active::All;
        }
        let pixels = (rect.y0..rect.y1).flat_map(|y| (rect.x0..rect.x1).map(move |x| frame.contains(x, y)));
        return Active::Mask(pixels.collect());
    };
    // Intersect displaced ink with the actual map, not just the canvas
    // apron. Original content may itself be a legal off-canvas source.
    let query = |area: Rect, (dx, dy, radius): (i32, i32, i32)| {
        let map = if (dx, dy, radius) == (0, 0, 0) { bounds } else { frame };
        let output = area.intersect(&map);
        if output.is_empty() {
            return None;
        }
        let input = output.translate(dx.saturating_neg(), dy.saturating_neg());
        let region = source_window(input, map, bounds, radius);
        (!region.is_empty()).then_some((map, output, region))
    };
    // Bound all requests to this node by the ancestor's actual sampling
    // window. Adjacent tiles share this same limit. Rounding every request
    // out to the tile grid would add an entire tile per level of blur.
    let envelope = footprints.iter().filter_map(|&f| query(cx.window, f).map(|(_, _, r)| r)).reduce(|a, b| a.union(&b));
    let Some(window) = envelope else { return Active::None };
    let nested = Work { window, ..*cx };
    let mut out = vec![false; rect.width() as usize * rect.height() as usize];
    for f @ (dx, dy, radius) in footprints {
        let Some((map, output, region)) = query(rect, f) else { continue };
        for tile in region.tiles() {
            let r = tile.rect().intersect(&window).intersect(&map);
            let step = shape_tile(base, r, &nested);
            if !matches!(step, Step::Disabled) {
                effect_support(&step, r.translate(dx, dy), rect, output, radius, &mut out);
            }
        }
    }
    Active::Mask(out)
}

/// Cold query (including historical prefixes) for a hard, unaligned solid
/// shape. A rasterizer sums f32 cell deltas from its leftmost column. Preserve
/// each part's own clipped origin, even for a one-pixel request on a later page.
pub fn split_ink<F: Fn(Rect) -> Vec<[f32; 4]>>(
    sh: &photocraft_doc::vector::ShapeLayer,
    canvas: Rect,
    rect: Rect,
    compile: impl Fn(&photocraft_doc::vector::ShapeLayer) -> (Option<Rect>, F),
) -> Vec<f32> {
    let alpha = |fill, stroke| {
        let (bounds, render) = compile(&photocraft_doc::vector::ShapeLayer { path: sh.path.clone(), fill, stroke, ..Default::default() });
        let mut bytes = vec![0; rect.width() as usize * rect.height() as usize];
        let bounds = bounds.unwrap_or(Rect::EMPTY).intersect(&canvas);
        let part = bounds.intersect(&rect);
        if !part.is_empty() {
            // At most one tile of scratch, or one source row if wider.
            let width = (part.x1 - bounds.x0) as usize;
            let rows = ((photocraft_geom::TILE_SIZE as usize).pow(2) / width).max(1);
            for y in (part.y0..part.y1).step_by(rows) {
                let band = Rect::new(bounds.x0, y, part.x1, part.y1.min(y.saturating_add(rows as i32)));
                for (dy, row) in render(band).chunks_exact(width).enumerate() {
                    let offset = ((y - rect.y0) as usize + dy) * rect.width() as usize + (part.x0 - rect.x0) as usize;
                    for (x, p) in row[(part.x0 - bounds.x0) as usize..].iter().enumerate() {
                        photocraft_color::write_sample(&mut bytes, SampleType::U8, offset + x, p[3]);
                    }
                }
            }
        }
        bytes
    };
    let mut stroke = alpha(None, sh.stroke.clone());
    if let Some(cache) = &sh.cache {
        let fill = alpha(sh.fill.clone(), None);
        let mut pixels = vec![[0; 4]; fill.len()];
        cache.read_rgba8_into(rect, &mut pixels);
        // Exact support of shape_split::fit_sample for RGBA8. An opaque fill
        // keeps the path stroke. Otherwise any positive byte difference
        // divided by the uncovered fraction is at least one output level.
        for ((s, f), p) in stroke.iter_mut().zip(fill).zip(pixels) {
            if f < 255 {
                *s = p[3].saturating_sub(f);
            }
        }
    }
    stroke.into_iter().map(|s| f32::from(s != 0)).collect()
}

/// With zero Fill the split stroke alone paints. Its fitted alpha can differ
/// from the combined cache, and the path can draw even without a cache.
fn split_clip_active(layer: &Layer, rect: Rect, reach: Rect, cx: &Work) -> Active {
    let area = rect.intersect(&cx.canvas).intersect(&reach);
    if area.is_empty() || layer.opacity == 0.0 {
        return Active::None;
    }
    let mut covered = vec![false; rect.width() as usize * rect.height() as usize];
    for tile in area.tiles() {
        let part = tile.rect().intersect(&area);
        let alpha = (cx.shape)(layer, part);
        for y in part.y0..part.y1 {
            let src = (y - part.y0) as usize * part.width() as usize;
            let dst = (y - rect.y0) as usize * rect.width() as usize + (part.x0 - rect.x0) as usize;
            for x in 0..part.width() as usize {
                covered[dst + x] = alpha[src + x] > 0.0;
            }
        }
    }
    if covered.contains(&true) { mask_active(layer, rect, cx, Active::Mask(covered)) } else { Active::None }
}

/// Where `base` (with its clipped layers) may alter the backdrop in a way outside the byte model.
fn group_active(base: &Layer, clipped: &[Layer], rect: Rect, cx: &Work, need: Need) -> Active {
    if need == Need::Shape && matches!(base.content, LayerContent::Adjustment(_)) {
        return Active::None;
    }
    if matches!(base.content, LayerContent::Adjustment(_)) || (cx.shapeless)(base) {
        // Even a masked adjustment quantizes the whole backdrop after it draws.
        return Active::All;
    }
    if has_effects(base) {
        let active = effect_active(base, rect, cx);
        return match crate::masks::hiding(base) {
            Some(mask) => mask_active(&mask, rect, cx, active),
            None => active,
        };
    }
    if let LayerContent::Group(g) = &base.content {
        let isolated = need == Need::Shape || !passes_through(base, clipped, !base.blend_if.is_default());
        if base.frame.is_some() || g.artboard.is_some() || g.frame_stroke.is_some() || (!isolated && !base.advanced.is_default()) {
            return Active::All;
        }
        if base.opacity == 0.0 || !g.children.iter().any(|c| c.visible) {
            return Active::None;
        }
        let plain = !isolated
            && !base.clipped
            && base.blend == BlendMode::PassThrough
            && base.fill_opacity == 1.0
            && base.opacity == 1.0
            && base.video.is_none()
            && base.excluded_channels == 0
            && base.blend_if.is_default();
        let masked = (plain || isolated || base.clipped) && (base.mask.is_some() || base.vector_mask.is_some());
        let child_need = if isolated {
            Need::Shape
        } else if plain && !masked && need == Need::Float {
            Need::Float
        } else {
            Need::Coverage
        };
        let children = stack_active(&g.children, rect, cx, child_need);
        if child_need == Need::Float {
            return children.union(group_clips(base, clipped, rect, cx, None));
        }
        if !masked || matches!(children, Active::None) {
            return children;
        }
        // Only the pass-through mix uses the original group's rectangle.
        // Shape, effect and isolated projections keep ordinary coverage.
        let mask = if plain { (cx.group_mask)(base, rect, !clipped.is_empty()).values } else { (cx.mask)(base, rect) };
        return masked_content(children, mask);
    }
    // A closed inside stroke stays within the path. Require a finite reach:
    // a nontransparent cache default can affect the fit across distant tiles.
    if need == Need::ReplacementClip
        && base.clipped
        && base.fill_opacity == 0.0
        && (0.0..=1.0).contains(&base.opacity)
        && let LayerContent::Shape(sh) = &base.content
        && plain_normal(base)
        && !sh.has_soft_mask()
        && !sh.use_aligned_rendering
        && !sh.path.inverted
        && matches!(sh.fill, Some(Fill::Solid(_)))
        && sh.stroke.as_ref().is_some_and(|s| s.align == photocraft_doc::vector::StrokeAlign::Inside && matches!(s.paint, Fill::Solid(_)))
        && sh.path.subpaths.iter().all(|p| p.closed)
        && sh.cache.as_ref().is_none_or(|s| s.format() == PixelFormat::RGBA8)
        && let Some(reach) = (cx.reach)(base)
    {
        return split_clip_active(base, rect, reach, cx);
    }
    // Plain direct clips draw atop the replacement at Opacity × Fill.
    // Stroke splits and special blending options cannot use this shortcut.
    if need == Need::ReplacementClip
        && base.clipped
        && (0.0..=1.0).contains(&base.opacity)
        && (0.0..=1.0).contains(&base.fill_opacity)
        && let Some(ByteBase::Pixels(s)) = plain_byte_source(base)
    {
        if base.opacity == 0.0 || base.fill_opacity == 0.0 {
            return Active::None;
        }
        // Raster and shape coverage already reads the layer surface below.
        if matches!(base.content, LayerContent::Fill(_)) {
            return if empty_rgba8_window(s, rect) { Active::None } else { surface_coverage(base, s, rect, cx) };
        }
    }
    match &base.content {
        LayerContent::Fill(f) => {
            if base.fill_cache.is_some() {
                return Active::All;
            }
            let solid = match f {
                Fill::Solid(c) => c.alpha > 0.0,
                _ => true,
            };
            if !solid {
                return Active::None;
            }
            mask_active(base, rect, cx, Active::All)
        }
        _ => {
            // A filtered cache may fall back at its filter mask. It and non-raster
            // children of a fractional mix retain their full coverage guard.
            let candidate = match need {
                Need::Coverage | Need::Shape | Need::ReplacementClip => None,
                Need::FractionalMix if !matches!(base.content, LayerContent::Raster(_)) => None,
                _ if filtered_cache(base) => None,
                _ => plan(base),
            };
            pixel_dependency(base, clipped, rect, cx, candidate)
        }
    }
}

fn filtered_cache(layer: &Layer) -> bool {
    matches!(&layer.content, LayerContent::Smart(so) if !so.smart_filters.is_empty())
}

fn pixel_dependency(base: &Layer, clipped: &[Layer], rect: Rect, cx: &Work, candidate: Option<Plan>) -> Active {
    if base.opacity == 0.0 && base.advanced.is_default() {
        return Active::None;
    }
    if clipped.is_empty() && candidate.is_some_and(|p| !p.masked && !p.needs_opaque_source()) {
        return Active::None;
    }
    let clips = if candidate.is_some() && !clipped.is_empty() { stack_active(clipped, rect, cx, Need::Coverage) } else { Active::None };
    pixel_active(base, rect, cx, candidate, clips)
}

/// Dilate one document-space source window into the output. The latest
/// covered row in each column is enough to slide the square neighbourhood.
fn effect_support(source: &Step, area: Rect, rect: Rect, output: Rect, margin: i32, out: &mut [bool]) {
    let dst = area.inflate(margin).intersect(&output);
    let mut columns = vec![None; area.width() as usize];
    let mut sy = area.y0;
    for y in dst.y0..dst.y1 {
        while sy < area.y1 && sy <= y.saturating_add(margin) {
            let row = (sy - area.y0) as usize * columns.len();
            for (x, last) in columns.iter_mut().enumerate() {
                if source.permits(row + x) {
                    *last = Some(sy);
                }
            }
            sy += 1;
        }
        let mut sx = area.x0;
        let mut last = None;
        for x in dst.x0..dst.x1 {
            while sx < area.x1 && sx <= x.saturating_add(margin) {
                if columns[(sx - area.x0) as usize].is_some_and(|v| v >= y.saturating_sub(margin)) {
                    last = Some(sx);
                }
                sx += 1;
            }
            if last.is_some_and(|v| v >= x.saturating_sub(margin)) {
                out[(y - rect.y0) as usize * rect.width() as usize + (x - rect.x0) as usize] = true;
            }
        }
    }
}

/// Only exact zero cancels the contribution, including at feathered edges.
fn mask_active(base: &Layer, rect: Rect, cx: &Work, content: Active) -> Active {
    if matches!(content, Active::None) {
        return content;
    }
    masked_content(content, (cx.mask)(base, rect))
}

fn masked_content(content: Active, mask: Option<Vec<f32>>) -> Active {
    let Some(mask) = mask else { return content };
    let active = content.except(&mask, 0.0);
    recycle_mask(Some(mask));
    active
}

/// Read native alpha one document row at a time. In particular, a tiny
/// positive sample must not disappear through an RGBA8 conversion.
fn surface_coverage(base: &Layer, s: &Surface, rect: Rect, cx: &Work) -> Active {
    let mv = (cx.mask)(base, rect);
    let mut row = vec![[0.0; 4]; rect.width() as usize];
    let mut active = Vec::with_capacity(row.len() * rect.height() as usize);
    for y in rect.y0..rect.y1 {
        s.read_rgba_into(Rect::new(rect.x0, y, rect.x1, y + 1), &mut row);
        for p in &row {
            active.push(p[3] * mv.as_ref().map_or(1.0, |m| m[active.len()]) > 0.0);
        }
    }
    recycle_mask(mv);
    Active::Mask(active)
}

/// Active where a pixel-backed layer has content alpha and mask coverage above zero.
fn pixel_active(base: &Layer, rect: Rect, cx: &Work, candidate: Option<Plan>, clips: Active) -> Active {
    let Some(s) = base.surface() else {
        return Active::None;
    };
    if !s.format().alpha {
        return mask_active(base, rect, cx, Active::All);
    }
    if !s.has_tiles_in(rect) && s.default_pixel().last().is_some_and(|a| *a <= 0.0) {
        return Active::None;
    }
    if s.format().sample != SampleType::U8 {
        return surface_coverage(base, s, rect, cx);
    }
    let mv = (cx.mask)(base, rect);
    let n = rect.width() as usize * rect.height() as usize;
    let mut px = vec![[0u8; 4]; n];
    s.read_rgba8_into(rect, &mut px);
    let active = px
        .iter()
        .enumerate()
        .map(|(i, p)| {
            let mask = mv.as_ref().map(|m| m[i]);
            let alpha = f32::from(p[3]) / 255.0 * mask.unwrap_or(1.0);
            alpha > 0.0 && candidate.is_none_or(|plan| clips.contains(i) || byte_alpha(alpha, mask, plan).is_none())
        })
        .collect();
    recycle_mask(mv);
    Active::Mask(active)
}

/// Decisions indexed by real clipping units. A group owns just its children's
/// steps. Uniform steps need no bitmap, mixed ones store one bit per sample.
#[derive(Clone, Default, PartialEq)]
pub enum Step {
    #[default]
    Disabled,
    Safe,
    Mixed(Rc<[u64]>, Rect),
    Group(Rc<[Step]>),
}

impl Step {
    pub fn permits(&self, i: usize) -> bool {
        match self {
            Self::Safe => true,
            Self::Mixed(bits, _) => bits.get(i / 64).is_some_and(|word| word & (1u64 << (i % 64)) != 0),
            _ => false,
        }
    }

    fn packed(bits: Vec<u64>, count: usize, rect: Rect) -> Self {
        if count == 0 {
            Self::Disabled
        } else if count == rect.width() as usize * rect.height() as usize {
            Self::Safe
        } else {
            Self::Mixed(bits.into(), rect)
        }
    }
}

/// Only an actual replacement can establish a byte backdrop independently of
/// the reverse pass. Neither a rounded texture nor a coincidental float value
/// carries that proof.
enum ByteBase<'a> {
    OpaqueSolid,
    Pixels(&'a Surface),
}

// An absent tile still supplies the surface default. Check both before
// sampling a feathered mask, which can require the entire canvas.
fn empty_rgba8_window(s: &Surface, rect: Rect) -> bool {
    !s.has_tiles_in(rect) && s.default_pixel().last() == Some(&0.0)
}

fn plain_normal(l: &Layer) -> bool {
    l.blend == BlendMode::Normal
        && l.advanced.is_default()
        && l.blend_if.is_default()
        && l.excluded_channels == 0
        && !has_effects(l)
        && l.frame.is_none()
        && l.video.is_none()
}

fn plain_byte_source(l: &Layer) -> Option<ByteBase<'_>> {
    if !plain_normal(l) {
        return None;
    }
    let surface = match &l.content {
        // Unclipped rasters keep their own plan and fallback rules.
        LayerContent::Raster(s) if l.clipped => s,
        // Both content renderers select a matching cache in document coordinates.
        // Its pixels, including missing tiles, can differ from the declared solid.
        LayerContent::Fill(f @ Fill::Solid(c)) => match &l.fill_cache {
            Some(cache) if cache.fill == *f => &cache.surface,
            None if c.mode == ColorMode::Rgb && c.alpha == 1.0 && c.c[..3].iter().all(|&v| byte_of(v).is_some()) => return Some(ByteBase::OpaqueSolid),
            _ => return None,
        },
        // Plain shapes use the original cache on both backends. A vector
        // stroke can instead split the layer into separately rendered parts.
        LayerContent::Shape(sh) if sh.stroke.is_none() && !sh.has_soft_mask() => sh.cache.as_ref()?,
        // The path feather is already in the cached alpha. Only the forward
        // replacement scan may use its opaque interior, never a direct clip.
        LayerContent::Shape(sh)
            if !l.clipped
                && sh.fill.is_some()
                && sh.stroke.is_none()
                && sh.density == 1.0
                && sh.feather.is_finite()
                && sh.feather > 0.0
                && l.mask.is_none()
                && l.vector_mask.is_none() =>
        {
            sh.cache.as_ref()?
        }
        _ => return None,
    };
    (surface.format() == PixelFormat::RGBA8).then_some(ByteBase::Pixels(surface))
}

fn child_tail(layer: &Layer, children: &[Layer], group: &GroupMask, rect: Rect, cx: &Work, outer: ByteTail) -> ByteTail {
    let Some(mask) = group.values.as_deref() else { return outer };
    if mask.iter().all(|&k| k == 1.0) {
        return outer;
    }
    // Retain the existing ordinary byte-mask raster chain through fractional
    // group coverage. A Smart child, soft edge or unknown mix stays in float.
    let stored =
        layer.vector_mask.is_none() && layer.mask.as_ref().is_some_and(|m| m.feather == 0.0 && m.density == 1.0 && m.surface.format() == PixelFormat::GRAY8);
    if !stored && !group.hard_rectangle {
        return outer.including(Active::All.except(mask, 1.0), rect);
    }
    let blocked = stack_active(children, rect, cx, Need::FractionalMix);
    // Even a hidden clip selects the general rasterizer. Only its pixels
    // that already equal a GRAY8 sample may use the byte-mask rule.
    let blocked = if group.hard_rectangle && mask.iter().any(|&v| byte_of(v).is_none()) {
        blocked.union(Active::Mask(mask.iter().map(|&v| byte_of(v).is_none()).collect()))
    } else {
        blocked
    };
    outer.including(blocked.except(mask, 1.0), rect)
}

/// A proof is about provenance, never about a sampled accumulator value.
struct Scan<'a> {
    rect: Rect,
    cx: &'a Work<'a>,
    known: Vec<bool>,
}

impl Scan<'_> {
    fn stack(&mut self, layers: &[Layer], outer: ByteTail) -> Rc<[Step]> {
        let tails = stack_tails(layers, self.rect, self.cx, outer);
        let mut out = Vec::with_capacity(tails.len());
        for ((i, j), tail) in clipping_groups(layers).zip(tails) {
            let base = &layers[i];
            let clips = &layers[i + 1..j];
            let step = if !base.visible {
                Step::Disabled
            } else if let Some(p) = plan(base) {
                self.pixel(base, clips, p, tail)
            } else if let LayerContent::Group(g) = &base.content
                && passes_through(base, clips, !base.blend_if.is_default())
                && g.artboard.is_none()
                && base.opacity == 1.0
                && base.fill_opacity == 1.0
                && base.advanced.is_default()
                && base.excluded_channels == 0
                && g.frame_stroke.is_none()
                && base.video.is_none()
            {
                self.group(base, &g.children, clips, tail)
            } else {
                self.other(base, clips);
                Step::Disabled
            };
            out.push(step);
        }
        out.into()
    }

    fn group(&mut self, base: &Layer, children: &[Layer], clips: &[Layer], outer: ByteTail) -> Step {
        // Any adjacent clip selects the general sampler. Only actual overlap
        // can block rounding in the children when a clip becomes visible.
        let group = (self.cx.group_mask)(base, self.rect, !clips.is_empty());
        let clips = group_clips(base, clips, self.rect, self.cx, Some(&group));
        let tail = child_tail(base, children, &group, self.rect, self.cx, outer);
        let mask = group.values;
        let before = mask.as_ref().map(|_| self.known.clone());
        let mixed = mask.as_ref().filter(|m| m.iter().any(|&v| v != 0.0 && v != 1.0)).map(|_| stack_active(children, self.rect, self.cx, Need::Coverage));
        let steps = self.stack(children, tail.including(clips.clone(), self.rect));
        for (i, known) in self.known.iter_mut().enumerate() {
            if clips.contains(i) {
                *known = false;
            } else if let (Some(m), Some(old)) = (&mask, &before)
                && m[i] != 1.0
            {
                // A fractional mix cannot destroy the proof where no
                // child could change the original backdrop.
                *known = old[i] && (m[i] == 0.0 || mixed.as_ref().is_some_and(|a| !a.contains(i)));
            }
        }
        recycle_mask(mask);
        Step::Group(steps)
    }

    fn other(&mut self, base: &Layer, clips: &[Layer]) {
        if !base.clipped
            && base.opacity == 1.0
            && base.fill_opacity == 1.0
            && let Some(source) = plain_byte_source(base)
        {
            let need = match source {
                ByteBase::Pixels(s) if empty_rgba8_window(s, self.rect) => return,
                ByteBase::Pixels(_) => Need::ReplacementClip,
                ByteBase::OpaqueSolid => Need::Coverage,
            };
            let mask = (self.cx.mask)(base, self.rect);
            let clips = stack_active(clips, self.rect, self.cx, need);
            let replace = |i: usize, known: &mut bool, alpha: u8, in_bounds: bool| {
                let k = mask.as_ref().map_or(1.0, |m| m[i]);
                if alpha != 0 && k != 0.0 {
                    *known = in_bounds && alpha == 255 && k == 1.0 && !clips.contains(i);
                }
            };
            match source {
                ByteBase::OpaqueSolid => self.known.iter_mut().enumerate().for_each(|(i, known)| replace(i, known, 255, true)),
                ByteBase::Pixels(surface) => {
                    // GPU shape clips end at the canvas. A CPU overhang can
                    // still consume the backdrop, but cannot establish it.
                    let bounds = if matches!(base.content, LayerContent::Shape(_)) { self.cx.canvas } else { self.rect };
                    let mut row = vec![[0; 4]; self.rect.width() as usize];
                    for y in self.rect.y0..self.rect.y1 {
                        surface.read_rgba8_into(Rect::new(self.rect.x0, y, self.rect.x1, y + 1), &mut row);
                        let offset = (y - self.rect.y0) as usize * row.len();
                        for (x, p) in row.iter().enumerate() {
                            let i = offset + x;
                            replace(i, &mut self.known[i], p[3], bounds.contains(self.rect.x0 + x as i32, y));
                        }
                    }
                }
            }
            recycle_mask(mask);
        } else if self.known.iter().any(|v| *v) {
            let coverage = group_active(base, clips, self.rect, self.cx, Need::Coverage);
            for (i, known) in self.known.iter_mut().enumerate() {
                *known &= !coverage.contains(i);
            }
        }
    }

    fn pixel(&mut self, base: &Layer, clips: &[Layer], p: Plan, tail: ByteTail) -> Step {
        let Some(s) = rgb8_surface(base) else { return Step::Disabled };
        if p.opacity_byte == 0 || empty_rgba8_window(s, self.rect) {
            return Step::Disabled;
        }
        let mask = (self.cx.mask)(base, self.rect);
        let filter = match &base.content {
            LayerContent::Smart(so) => so.filter_mask.as_ref().map(|m| m.surface.read_region(self.rect)),
            _ => None,
        };
        let clips = stack_active(clips, self.rect, self.cx, Need::Coverage);
        let mut bits = vec![0u64; self.known.len().div_ceil(64)];
        let mut count = 0;
        let mut row = vec![[0; 4]; self.rect.width() as usize];
        for y in self.rect.y0..self.rect.y1 {
            s.read_rgba8_into(Rect::new(self.rect.x0, y, self.rect.x1, y + 1), &mut row);
            let offset = (y - self.rect.y0) as usize * row.len();
            for (x, src) in row.iter().enumerate() {
                let i = offset + x;
                let m = mask.as_ref().map(|v| v[i]);
                let a = f32::from(src[3]) / 255.0 * m.unwrap_or(1.0);
                if a == 0.0 {
                    continue;
                }
                let source = !clips.contains(i) && filter.as_ref().is_none_or(|v| v[i] == 1.0);
                let replaces = source && p.mode == BlendMode::Normal && p.opacity_byte == 255 && a == 1.0;
                let safe = match &tail {
                    ByteTail::Safe => true,
                    ByteTail::Disabled => false,
                    ByteTail::Mask(m, _) => !m[i],
                };
                let round = !replaces && source && self.known[i] && safe && byte_alpha(a, m, p).is_some();
                self.known[i] = replaces || round;
                if round {
                    bits[i / 64] |= 1u64 << (i % 64);
                    count += 1;
                }
            }
        }
        recycle_mask(mask);
        recycle_mask(filter);
        Step::packed(bits, count, self.rect)
    }
}

/// Call once per bounded RGB8 window, even when resuming after a checkpoint.
pub fn analyze(layers: &[Layer], rect: Rect, inputs: &Inputs) -> Rc<[Step]> {
    if rect.is_empty() {
        return Rc::default();
    }
    let work = Work { inputs, window: rect, shapes: &Default::default() };
    let mut scan = Scan { rect, cx: &work, known: vec![false; rect.width() as usize * rect.height() as usize] };
    scan.stack(layers, ByteTail::Safe)
}
