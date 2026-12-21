//! RGB8 layer rounding over an opaque byte-aligned backdrop.
//!
//! * effective coverage `c = Q(alpha × opacity / 255)`, where `alpha` is the source alpha times
//!   the user mask (at most one of the two partial: both partial keeps the float path);
//! * blend colour `q`: Normal `s`; Soft Light `Q(b + (b − Q(b²/255))·(2s−255)/255)` for `s < 128`
//!   and `Q(b + (Q(255·D(b/255)) − b)·(2s−256)/255)` for `s ≥ 128` (`D` the W3C piecewise curve
//!   the soft-light blend already uses); Overlay `Q(2bs/255)` / `Q(255 − 2(255−b)(255−s)/255)`
//!   (lower/upper half); Exclusion `b + s − 2·Q(bs/255)`;
//! * layer output `Q(b + (q − b)·c/255)`.
//!
//! `Q` rounds half up. The CPU path is limited to stored RGBA8 layers with ordinary
//! blending options. Later consumers outside this model need the floating-point
//! backdrop, so the reverse pass tracks their coverage before drawing each layer.

use std::cell::RefCell;
use std::rc::Rc;

use photocraft_color::{ColorMode, SampleType};
use photocraft_rgb8::policy::{self, Plan, byte_alpha, byte_of};
pub(crate) use photocraft_rgb8::policy::{Step as ByteTail, qualifies_static};

use super::{BlendMode, Ctx, Layer, Rect, blend, psblend};

thread_local! {
    static CURRENT: RefCell<ByteTail> = const { RefCell::new(ByteTail::Disabled) };
}

fn current() -> ByteTail {
    CURRENT.with(|c| c.borrow().clone())
}

fn replace(tail: ByteTail) -> ByteTail {
    CURRENT.with(|c| std::mem::replace(&mut *c.borrow_mut(), tail))
}

/// Restores the previous tail state on drop (also on unwind).
pub(crate) struct TailGuard(Option<ByteTail>);

impl TailGuard {
    pub(crate) fn set(tail: ByteTail) -> Self {
        TailGuard(Some(replace(tail)))
    }
}

impl Drop for TailGuard {
    fn drop(&mut self) {
        if let Some(prev) = self.0.take() {
            replace(prev);
        }
    }
}

/// Runs `f` with the RGB8 byte path disabled (isolated group content, clipped groups, ...).
pub(crate) fn disabled<R>(f: impl FnOnce() -> R) -> R {
    let _guard = TailGuard::set(ByteTail::Disabled);
    f()
}

pub(crate) fn group_mask(layer: &Layer, rect: Rect, clipped_above: bool, cx: &Ctx) -> photocraft_rgb8::rectangles::GroupMask {
    let clipped_above = clipped_above || cx.isolated_clipping_base == Some(layer.id);
    photocraft_rgb8::rectangles::sample_group(layer, cx.fx_rgb8, clipped_above, rect, |vm| cx.vector_masks.rectangles(vm), |r| crate::mask_vals(layer, r, cx))
}

pub(crate) fn stack_tails(layers: &[Layer], rect: Rect, cx: &Ctx, render_mode: Option<ColorMode>) -> Rc<[ByteTail]> {
    match current() {
        ByteTail::Group(children) => children,
        ByteTail::Safe if cx.depth == SampleType::U8 && cx.mode == ColorMode::Rgb && render_mode.is_none() => {
            let inputs = policy::Inputs {
                canvas: cx.canvas,
                angle: cx.light.angle,
                curve: crate::adjust::contour_curve_lut,
                mask: &|l, r| crate::mask_vals(l, r, cx),
                group_mask: &|l, r, clipped| group_mask(l, r, clipped, cx),
                shape: &|l, r| {
                    if l.clipped
                        && !policy::has_effects(l)
                        && crate::split_layer_fill(l)
                        && let photocraft_doc::LayerContent::Shape(sh) = &l.content
                    {
                        if let Some(stroke) = crate::shape_split::cached_stroke(sh, cx.canvas, r) {
                            return stroke.read_region(r).as_chunks::<4>().0.iter().map(|p| p[3]).collect();
                        }
                        return policy::split_ink(sh, cx.canvas, r, |part| {
                            let c = photocraft_vector::CompiledShape::new(part, photocraft_vector::DEFAULT_TOLERANCE, cx.canvas);
                            (c.bounds(), move |r| c.render_rgba(r))
                        });
                    }
                    crate::extents::effect_shape(l, r, cx)
                },
                reach: &crate::effects_reach,
                margin: crate::effects::margin,
                source: crate::advanced::effects_source,
                shapeless: crate::advanced::shapeless,
                stroke: &|l| crate::shape_split::frame_stroke(l, cx.canvas, cx.depth),
            };
            policy::analyze(layers, rect, &inputs)
        }
        _ => Rc::default(),
    }
}

pub(crate) fn view(rect: Rect) -> Option<ByteTail> {
    match current() {
        s @ ByteTail::Safe => Some(s),
        ByteTail::Mixed(bits, r) if rect == r => Some(ByteTail::Mixed(bits, r)),
        _ => None,
    }
}

pub(crate) fn plan(layer: &Layer, cx: &Ctx, render_mode: Option<ColorMode>) -> Option<Plan> {
    if cx.depth != SampleType::U8 || cx.mode != ColorMode::Rgb || render_mode.is_some() {
        return None;
    }
    policy::plan(layer)
}

// ---- Byte arithmetic (all channels 0..=255, Q rounds half up) ----

/// `Q(n / 255)` for `n <= 255·255`.
#[inline]
fn quantize_div255(n: u32) -> u8 {
    debug_assert!(n <= 65_025);
    ((2 * n + 255) / 510) as u8
}

fn blend_byte(mode: BlendMode, b: u32, s: u32) -> u32 {
    match mode {
        BlendMode::Normal => s,
        BlendMode::Overlay => {
            if b < 128 {
                u32::from(quantize_div255(2 * b * s))
            } else {
                u32::from(quantize_div255(65_025 - 2 * (255 - b) * (255 - s)))
            }
        }
        BlendMode::SoftLight => soft_light_byte(b, s),
        BlendMode::Exclusion => {
            let p = u32::from(quantize_div255(b * s));
            b + s - 2 * p
        }
        _ => s,
    }
}

fn soft_light_byte(b: u32, s: u32) -> u32 {
    let n: i64 = if s < 128 {
        let sq = i64::from(quantize_div255(b * b));
        255 * i64::from(b) + (i64::from(b) - sq) * (2 * i64::from(s) - 255)
    } else {
        let x = f64::from(b) / 255.0;
        let d = if x <= 0.25 { ((16.0 * x - 12.0) * x + 4.0) * x } else { x.sqrt() };
        let db = (d * 255.0 + 0.5).floor() as i64;
        255 * i64::from(b) + (db - i64::from(b)) * (2 * i64::from(s) - 256)
    };
    ((2 * n + 255) / 510) as u32
}

/// One pixel with the byte rules; `None` keeps the float path (precondition not met).
fn byte_pixel(b: [f32; 4], s: [f32; 4], mask: Option<f32>, plan: Plan) -> Option<[f32; 4]> {
    if b[3] != 1.0 || plan.opacity_byte == 0 {
        return None;
    }
    let alpha_byte = byte_alpha(s[3], mask, plan)?;
    let bb = [byte_of(b[0])?, byte_of(b[1])?, byte_of(b[2])?];
    let ss = [byte_of(s[0])?, byte_of(s[1])?, byte_of(s[2])?];
    let cov = u32::from(quantize_div255(u32::from(alpha_byte) * u32::from(plan.opacity_byte)));
    let mut out = [0.0f32; 4];
    for c in 0..3 {
        let q = blend_byte(plan.mode, u32::from(bb[c]), u32::from(ss[c]));
        let mixed = quantize_div255(u32::from(bb[c]) * (255 - cov) + q * cov);
        out[c] = f32::from(mixed) / 255.0;
    }
    out[3] = 1.0;
    Some(out)
}

/// Blends one row of a qualifying layer. Pixels whose tail is unsafe, or whose backdrop/source is
/// not byte-aligned, keep the existing float formula (`composite_normal_rgb` for Normal, the
/// generic composite otherwise) bit for bit.
pub(crate) fn blend_row(dst: &mut [[f32; 4]], src: &[[f32; 4]], mask: Option<&[f32]>, plan: Plan, step: &ByteTail, offset: usize) {
    let n = dst.len().min(src.len());
    for i in 0..n {
        let b = dst[i];
        let s = src[i];
        let permitted = step.permits(offset + i);
        let m = mask.and_then(|m| m.get(i).copied());
        let out = permitted.then(|| byte_pixel(b, s, m, plan)).flatten();
        match out {
            Some(p) => dst[i] = p,
            None => {
                dst[i] = if plan.mode == BlendMode::Normal {
                    psblend::composite_normal_rgb(b, s, plan.opacity)
                } else {
                    blend::composite_gamma(plan.mode, b, s, plan.opacity, 1.0)
                };
            }
        }
    }
}
