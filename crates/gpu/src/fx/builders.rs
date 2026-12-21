use std::hash::{Hash, Hasher};
use std::sync::Arc;

use photocraft_compose::effects::{self as fx, BevelGeom, BevelPaint, FieldKind};
use photocraft_doc::{Bevel, BevelTechnique, BevelTexture, Contour, FxPaint, GlobalLight, Glow, GlowSource, GlowTechnique, Pattern, Satin, Shadow, StrokeFx};

use super::{B, In, StrokeShape, contour_lut, offset, stage};
use crate::plan::{Kernel, stroke_widths};

/// A flag as the shaders read it: 1.0 or 0.0.
fn flag(v: bool) -> f32 {
    f32::from(u8::from(v))
}

/// The one height width of the high-angle lighting path: the original `bevel_geom`
/// width `w = ceil(max(size,1)/2)`, an integer stepwise function of size. Four
/// pre-registered measurements have identical decodes at sizes 12.0009765625,
/// 12.25, 12.5, 12.75 and 13 (w=7), 14.25 and 15 (w=8), with 14.25 differing from
/// 13; so no adjacent-width interpolation belongs in the height component.
pub(super) fn effective_height_width(g: &BevelGeom) -> f32 {
    g.width
}

/// One tap of the normalised whole-window tent of integer width `j` (`(j-|i|)/j²`).
fn whole_tent(i: i32, j: i32) -> f32 {
    if i.abs() < j { (j - i.abs()) as f32 / (j * j) as f32 } else { 0.0 }
}

/// `(n, n+1, q)` of the normalised continuous kernel `(1-q) T_n + q T_{n+1}` for a
/// REAL width `x`; used only by the soften's own continuous kernel, never by the
/// height width. `q = f(n+1)^2 / ((1-f)n^2 + f(n+1)^2)`; integer `x` gives `q = 0`.
pub(super) fn effective_width_parts(x: f32) -> (i32, i32, f32) {
    let x = x.max(1.0);
    let n = x.floor() as i32;
    let f = x - n as f32;
    if f <= 0.0 {
        return (n, n, 0.0);
    }
    let a = (n * n) as f32;
    let b = ((n + 1) * (n + 1)) as f32;
    (n, n + 1, f * b / ((1.0 - f) * a + f * b))
}

/// The original `clip_emboss_exterior` / `rgb8_emboss_exterior` gate, called A below. Its
/// `w - 1` support and eligibility are unchanged; it is now independent of the lighting
/// blend, which may be active on fractional or odd widths where A is off.
pub(super) fn rgb8_transition_shape(bv: &Bevel, g: &BevelGeom) -> bool {
    bv.style == photocraft_doc::BevelStyle::Emboss
        && bv.technique == BevelTechnique::Smooth
        && matches!(bv.gloss_contour, Contour::Linear)
        && !bv.gloss_anti_alias
        && bv.contour.is_none()
        && bv.texture.is_none()
        && g.width > 2.0
        && g.width % 2.0 == 0.0
        && bv.size.fract() == 0.0
        && bv.soften.fract() == 0.0
        && bv.soften >= 0.0
        && bv.size + bv.soften <= fx::MAX_REACH
        && (0.0..=10.0).contains(&bv.depth)
}

/// The GPU's `program_for` byte flag equals the CPU's `eight_bit_rgb(doc)` for a Bevel:
/// the CPU's `fx_rgb8` context, with the DropShadow / Stroke byte-exterior exception that
/// `byte_exterior` applies only to those two effects. Unlike the CPU's `rgb8_emboss_exterior`
/// (which also checks `!shape.v.is_empty()`), the program has no shape yet; an empty region
/// never runs a stage (`sync_fx` returns early), so no map is produced either way.
///
/// Weight of the continuous lighting blend, decided separately from A: real `fx_rgb8`,
/// Smooth Emboss with a Linear gloss contour, no AA / contour / texture element, legal
/// finite altitude in `0..=90`, finite nonzero depth and finite size / soften within
/// `MAX_REACH`. `m = |depth| (1 - 1/(2w))` uses the single height width `w`,
/// `cot = 1 / tan(alt)`, `cot_c = m / (sqrt(1 + m²) + 1)`,
/// `u = clamp((1 - cot)/(1 - cot_c), 0, 1)`, `t = u² (3 - 2u)`.
/// Small sizes fade in over one pixel: the old `(x-2)` smoothstep equaled
/// `smoothstep(clamp(size-4,0,1))` for size in 4..5, so keep that continuous size
/// weight instead of turning it into a `ceil` jump. The continuous conservative
/// support bound fades `t` over the last pixel of slack `size/2 - soften - 1`
/// (reach <= size/2 + 2 soften + 3 vs margin = size + soften + 2), with no
/// isolated integer release. Cheap gates come before any kernel or LUT is built.
pub(super) fn smooth_emboss_transition(bv: &Bevel, g: &BevelGeom, light: &GlobalLight, rgb8: bool) -> f32 {
    let altitude = if bv.use_global_light { light.altitude } else { bv.altitude };
    if !rgb8
        || bv.style != photocraft_doc::BevelStyle::Emboss
        || bv.technique != BevelTechnique::Smooth
        || !matches!(bv.gloss_contour, Contour::Linear)
        || bv.gloss_anti_alias
        || bv.contour.is_some()
        || bv.texture.is_some()
        || !altitude.is_finite()
        || !(0.0..=90.0).contains(&altitude)
        || bv.depth == 0.0
        || !bv.depth.is_finite()
        || !bv.size.is_finite()
        || !bv.soften.is_finite()
        || bv.soften < 0.0
        || bv.size + bv.soften > fx::MAX_REACH
        || !(0.0..=10.0).contains(&bv.depth)
    {
        return 0.0;
    }
    let w = effective_height_width(g);
    let m = bv.depth.abs() * (1.0 - 1.0 / (2.0 * w));
    if m <= 0.0 {
        return 0.0;
    }
    // The CPU's exact f32 order: tan(90 deg) is a large negative value in f32, so the
    // endpoint sets cot = 0 and a negative tangent keeps the original path.
    let tan_alt = altitude.to_radians().tan();
    let cot = if altitude == 90.0 {
        0.0
    } else if tan_alt < 0.0 {
        return 0.0;
    } else {
        1.0 / tan_alt
    };
    let cot_c = m / ((1.0 + m * m).sqrt() + 1.0);
    if cot_c >= 1.0 {
        return 0.0;
    }
    let u = ((1.0 - cot) / (1.0 - cot_c)).clamp(0.0, 1.0);
    let t = u * u * (3.0 - 2.0 * u);
    let slack = (bv.size / 2.0 - bv.soften - 1.0).clamp(0.0, 1.0);
    let small = (bv.size - 4.0).clamp(0.0, 1.0);
    let fade = |v: f32| v * v * (3.0 - 2.0 * v);
    t * fade(slack) * fade(small)
}

/// One axis of the height: `(1 - t) (C_w * C_s) + t T_w` as a single symmetric LUT,
/// so each axis needs one `MBlur` pass. `C_s` is the unit kernel at `s < 1`; both
/// kernels are zero outside the region, which the finite-window guard above checks.
/// `w` is the single integer height width; there is no adjacent-width mixing and
/// hence only one whole-window tent, sharing the same radius `w - 1`.
pub(super) fn smooth_emboss_prefilter(w: i32, s: f32, t: f32) -> (i32, Vec<f32>) {
    let (rw, cw) = fx::tent_kernel(w as f32);
    let (rs, cs) = if s >= 1.0 { fx::tent_kernel(s) } else { (0, vec![1.0]) };
    let r = (rw + rs).max(w - 1);
    let mut k = vec![0.0f32; (2 * r + 1) as usize];
    let off = r - (rw + rs);
    for (i, &a) in cw.iter().enumerate() {
        for (j, &b) in cs.iter().enumerate() {
            k[(off + i as i32 + j as i32) as usize] += a * b;
        }
    }
    for (i, v) in k.iter_mut().enumerate() {
        let d = (i as i32 - r).abs();
        *v = (1.0 - t) * *v + t * whole_tent(d, w);
    }
    (r, k)
}

/// Dilation, whole window and byte Range for an outer glow. Match CPU outer_glow_map
/// both when building the map and when recovering its byte levels at paint time.
pub(crate) fn byte_glow(g: &Glow, rgb8: bool) -> Option<(f32, i32, f32)> {
    let (r, bw) = fx::spread_split(g.size, g.spread);
    let w = g.size - r;
    (rgb8
        && g.technique == GlowTechnique::Softer
        && matches!(g.contour, Contour::Linear)
        && matches!(g.paint, FxPaint::Color(_))
        && !g.anti_alias
        && g.noise == 0.0
        && (0.01..=1.0).contains(&g.range)
        && g.size <= fx::MAX_REACH
        && g.size.fract() == 0.0
        && g.spread > 0.0
        && r >= 1.0
        && w > 1.0
        && w != bw
        && g.size * g.spread != r)
        .then(|| (r, w as i32, (g.range * 255.0).round() / 255.0))
}

impl B {
    /// Drop or Inner Shadow stages. Returns the number of maps written.
    pub(super) fn shadow(&mut self, s: &Shadow, light: &GlobalLight, inner: bool, shape: StrokeShape) -> usize {
        // shadow_map
        let angle = if s.use_global_light { light.angle } else { s.angle };
        let (dx, dy) = offset(angle, s.distance);
        // #14933: a Size 1 inner shadow with Choke 0. `blur_kernel(1.0)` is the identity, and the
        // `× shape` step below would then remove the whole shadow, exactly as on the CPU. Both
        // compositors expand the inverted shape by the ¼–½–¼ taps instead
        // (`photocraft_compose::effects::size_one_kernel`, the kernel `shadow_map` applies).
        // #14934 / #14881: an Anti-aliased Inner or Drop Shadow takes the CPU's sub-pixel source
        // offset, on the CPU's gate only (`fx::aa_shift`: the Gaussian contour, and a Size and
        // Choke / Spread that leave the map a shift plus a blur that is not the identity). At a
        // Choke or Spread that dilates the CPU recomputes its dilation distance on the offset map
        // while this builder shifts the whole-pixel field of the unshifted shape, and at a blur of
        // width 1 the offset would be the whole map: both neighbours take no offset here — which
        // covers the Size 1 case above —, which is what keeps them equal on both compositors
        // (`anti_aliased_inner_shadow_gated_neighbours_match_the_cpu`,
        // `anti_aliased_drop_shadow_gated_neighbours_match_the_cpu`).
        let aa = fx::aa_shift(s.anti_alias, &s.contour, s.size, s.spread);
        let src = self.shift(In::Shape, dx + aa, dy + aa, if inner { 1.0 } else { 0.0 }, inner);
        if self.rgb8
            && !inner
            && matches!(shape, StrokeShape::Raster)
            && let Some(n) = super::byte_shadow_width(s)
        {
            let (r, bw) = fx::spread_split(s.size, s.spread);
            let spread = self.spread(src, r, false, dx, dy);
            let continuous = self.blur(spread, bw);
            self.finish(continuous, None, false, &s.contour, false, 0);
            // Two whole boxes sample n - 1 neighbours on either side. The
            // vertical pass writes a byte mask directly, without a LUT.
            let radius = (n - 1.0) as i32;
            let x = self.push(stage(Kernel::MBlur, Some(spread), None, [0.0, n - 1.0, 1.0, 0.0], radius));
            let mut y = stage(Kernel::MBlur, Some(x), None, [1.0, n - 1.0, 1.0, 0.0], radius);
            y.out = Some(1);
            self.stages.push(y);
            return 2;
        }
        let m = if inner && s.size == 1.0 && s.spread == 0.0 {
            self.conv(src, fx::size_one_kernel())
        } else {
            self.spread_blur(src, fx::spread_split(s.size, s.spread), inner, dx, dy)
        };
        self.finish(m, None, false, &s.contour, inner, 0);
        1
    }

    /// `src` spread or choked by the dilation radius `r` of the split `(r, bw)`, then blurred by
    /// its width `bw` (see `fx::spread_split`).
    fn spread_blur(&mut self, src: In, (r, bw): (f32, f32), inner: bool, dx: f32, dy: f32) -> In {
        if r <= 0.0 {
            return self.blur(src, bw);
        }
        let m = self.spread(src, r, inner, dx, dy);
        self.blur(m, bw)
    }

    fn spread(&mut self, src: In, r: f32, inner: bool, dx: f32, dy: f32) -> In {
        // The shifted map's distance field is the field shifted by the same whole pixels.
        let f = self.field(if inner { FieldKind::ChokeInside } else { FieldKind::StrokeOutside }, r);
        let d = if dx == 0.0 && dy == 0.0 {
            f
        } else {
            self.push(stage(Kernel::MShift, Some(f), None, [dx, dy, if inner { -0.5 } else { 1e10 }, 0.0], dx.abs().max(dy.abs()) as i32))
        };
        self.dilate(src, d, r)
    }

    /// Outer or Inner Glow stages, Precise or Softer. Returns the number of maps written.
    pub(super) fn glow(&mut self, g: &Glow, inner: bool) -> usize {
        if !inner && let Some((r, w, range)) = byte_glow(g, self.rgb8) {
            let d = self.field(FieldKind::StrokeOutside, r);
            let spread = self.dilate(In::Shape, d, r);
            // Two whole windows of opposite phase, including for even widths.
            let radius = w - 1;
            let taps = (-radius..=radius).map(|i| (w - i.abs()) as f32 / (w * w) as f32).collect();
            let m = self.conv(spread, (radius, taps));
            let mut finish = stage(Kernel::MFinish, Some(m), None, [0.0; 4], 0);
            finish.p1[0] = range;
            finish.out = Some(0);
            self.stages.push(finish);
            return 1;
        }
        // glow_map
        let center = inner && g.source == GlowSource::Center;
        let m = match g.technique {
            GlowTechnique::Softer if inner && g.source == GlowSource::Edge && g.size == 1.0 && g.spread == 0.0 => {
                let src = self.shift(In::Shape, 0.0, 0.0, 0.0, true);
                self.conv(src, fx::size_one_kernel())
            }
            GlowTechnique::Precise => {
                let d = self.field(if inner { FieldKind::Inside } else { FieldKind::Outside }, g.size);
                let solid = g.size * g.spread;
                let soft = (g.size + 1.0 - solid).max(1e-3);
                let alpha_distance_scale = fx::precise_outer_glow_alpha_distance_scale(g, inner);
                if alpha_distance_scale > 0.0 {
                    // Apply the contour in the same pass, before quantizing the final map.
                    let lut = fx::glow_paint_lut(g, inner);
                    let mut s = stage(Kernel::MGlow, Some(d), Some(In::Shape), [solid, soft, alpha_distance_scale, flag(lut.is_some())], 1);
                    s.lut = lut.map(Arc::new);
                    s.out = Some(0);
                    self.stages.push(s);
                    return 1;
                }
                self.push(stage(Kernel::MGlow, Some(d), None, [solid, soft, 0.0, 0.0], 0))
            }
            GlowTechnique::Softer => {
                // Inner glows spread 1 - alpha.
                // #14951: an Anti-aliased Outer Glow takes the CPU's sub-pixel source offset, on
                // the CPU's gate only (`fx::aa_shift`: the outer Softer path, the Gaussian contour,
                // and a Size and Spread that leave the map a shift plus a blur that is not the
                // identity; a zero offset adds no stage), and the Inner Glow (#14927) keeps today's
                // map. At a Spread that dilates the CPU recomputes its dilation distance on the
                // offset map while this path hands `dilate` the whole-pixel `StrokeOutside` field of
                // the unshifted shape, and at a blur of width 1 the offset would be the whole map:
                // both neighbours take no offset here, which is what keeps them equal on both
                // compositors (`anti_aliased_outer_glow_gated_neighbours_match_the_cpu`).
                let aa = fx::aa_shift(!inner && g.anti_alias, &g.contour, g.size, g.spread);
                let src = if inner { self.shift(In::Shape, 0.0, 0.0, 0.0, true) } else { self.shift(In::Shape, aa, aa, 0.0, false) };
                // #14950: a Size 1 outer glow with Spread 0. `blur_kernel(1.0)` is the identity, so
                // the glow would stay the hard layer alpha and reach no pixel outside the edge,
                // exactly as on the CPU. Both compositors expand it by the ¼–½–¼ taps instead
                // (`photocraft_compose::effects::size_one_kernel`, the kernel `glow_map` applies).
                if !inner && g.size == 1.0 && g.spread == 0.0 {
                    self.conv(src, fx::size_one_kernel())
                } else {
                    self.spread_blur(src, fx::spread_split(g.size, g.spread), inner, 0.0, 0.0)
                }
            }
        };
        // The same transfer as the CPU's `glow_map`, reach cap included (#11361).
        self.finish_glow(m, fx::glow_paint_lut(g, inner), inner, center);
        1
    }

    /// Satin stages. Returns the number of maps written.
    pub(super) fn satin(&mut self, s: &Satin) -> usize {
        // satin_map
        let (dx, dy) = offset(s.angle, fx::satin_distance(s));
        let kernel = if s.size == 1.0 { fx::size_one_kernel() } else { fx::tent_kernel(s.size) };
        // #14984: the CPU's Anti-aliased sub-pixel offset on both copies, on the CPU's gate.
        let aa = fx::satin_aa_shift(s.anti_alias, &s.contour, s.size);
        let a = self.shift(In::Shape, dx + aa, dy + aa, 0.0, false);
        let a = self.conv(a, kernel.clone());
        let c = self.shift(In::Shape, -dx + aa, -dy + aa, 0.0, false);
        let c = self.conv(c, kernel);
        self.finish_lut(a, Some(c), s.invert, fx::satin_lut(&s.contour), true, 0);
        1
    }

    /// Bevel and Emboss stages: the height map with its contour, texture and soften, then the shading. Returns the number of maps written.
    pub(super) fn bevel(&mut self, bv: &Bevel, light: &GlobalLight, patterns: &[Pattern], anchor: (f64, f64)) -> usize {
        // bevel_maps: a height map, then highlight and shadow shading.
        let g = fx::bevel_geom(bv);
        let t = smooth_emboss_transition(bv, &g, light, self.rgb8);
        if t > 0.0 {
            return self.smooth_emboss_shading(bv, &g, light, t);
        }
        let mut h = self.bevel_height(bv, &g);
        if let Some(c) = &bv.contour {
            // Contour element: the height through `bevel_contour_lut`.
            let mut st = stage(Kernel::MFinish, Some(h), None, [0.0, 0.0, 1.0, 0.0], 0);
            st.lut = Some(Arc::new(fx::bevel_contour_lut(c)));
            h = self.push(st);
        }
        if let Some(t) = &bv.texture
            && let Some(pat) = photocraft_doc::pattern::find(patterns, &t.id, &t.name).filter(|p| p.is_paintable())
        {
            let unit = if bv.depth.abs() > 1e-6 { (g.depth / bv.depth).abs().max(1e-3) } else { g.width.max(1.0) };
            h = self.bevel_texture(h, t, pat, unit, anchor);
        }
        if bv.soften >= 1.0 {
            h = self.conv(h, fx::tent_kernel(bv.soften));
        }
        self.bevel_shading(h, bv, &g, light)
    }

    /// Continuous RGB8 Smooth Emboss lighting with ONE integer width w: height in two
    /// directions, one binary support column/row pair B_w of radius w-1 (with on_bevel
    /// decoded separately from the corrected height), one signed lighting field and its
    /// two-axis soften with the soften's own continuous kernel, then two colour maps.
    /// Nine temporary stages in three MAP32 slots; the final two write MAP16.
    fn smooth_emboss_shading(&mut self, bv: &Bevel, g: &BevelGeom, light: &GlobalLight, t: f32) -> usize {
        let w = effective_height_width(g) as i32;
        let s = bv.soften;
        let support_radius = w - 1; // B_w's binary radius
        let (pr, pre) = if t >= 1.0 {
            // t=1 takes the whole-window height directly, with no C_w * C_s LUT.
            let r = support_radius;
            (r, (-r..=r).map(|i| whole_tent(i, w)).collect())
        } else {
            smooth_emboss_prefilter(w, s, t)
        };
        let lut = Arc::new(pre);
        // Height: the composite LUT in two MBlur passes (ordinary float LUT path).
        let mut hy = stage(Kernel::MBlur, Some(In::Shape), None, [0.0, pr as f32, 0.0, 0.0], pr);
        hy.lut = Some(lut.clone());
        let hy = self.push(hy);
        let mut hx = stage(Kernel::MBlur, Some(hy), None, [1.0, pr as f32, 0.0, 0.0], pr);
        hx.lut = Some(lut);
        let h = self.push(hx);

        // Binary support column then row, both of the SAME radius w-1. p1 = (t, A flag,
        // horizontal flag) and p3.x = radius; the shader keeps the coverage support
        // bit and the on_bevel bit independent so one can never replace the other.
        let a_on = self.rgb8 && rgb8_transition_shape(bv, g);
        let mut col = stage(Kernel::MBevelH, Some(In::Shape), None, [0.0, 1.0, 0.0, support_radius as f32], support_radius);
        col.p1 = [t, flag(a_on), 0.0, 0.0];
        col.p3 = [support_radius as f32, 0.0, 0.0, 0.0];
        let col = self.push(col);
        // Horizontal support from the column, reading A at ±(w-1); B is the corrected
        // height at ±1 (zero-filled at the chunk edge), for the original on_bevel test.
        // `input_radius` knows the support radius and B's ±1 read.
        let mut sup = stage(Kernel::MBevelH, Some(col), Some(h), [1.0, 0.0, 0.0, support_radius as f32], support_radius);
        sup.p1 = [t, flag(a_on), 1.0, 0.0]; // p1.z: horizontal (final) support pass
        sup.p3 = [support_radius as f32, 0.0, 0.0, 0.0];
        sup.radius = support_radius;
        let sup = self.push(sup);

        // One signed lighting field with the ORIGINAL g.depth, then two axes of
        // (1 - t) identity + t T_xs, where x_s = soften.max(1.0) is the soften's own
        // continuous effective width. Plain B::conv floats, never shadow_tent's byte
        // path; the field stays in MAP32.
        let k = self.bevel_light_field(h, g.depth, bv, light);
        let (ns, _, qs) = effective_width_parts(s.max(1.0));
        let rs = ns - 1 + i32::from(qs > 0.0);
        let taps: Vec<f32> = (-rs..=rs).map(|i| (1.0 - t) * f32::from(i == 0) + t * ((1.0 - qs) * whole_tent(i, ns) + qs * whole_tent(i, ns + 1))).collect();
        let k = self.conv(k, (rs, taps));
        let altitude = if bv.use_global_light { light.altitude } else { bv.altitude };
        let se = altitude.to_radians().sin();
        for (out, which) in [0.0, 1.0].into_iter().enumerate() {
            let mut st = stage(Kernel::MBevelShade, Some(k), Some(sup), [se, se, se, se], 0);
            st.p1 = [1.0, 2.0, which, 2.0]; // p1.w > 1.5: split the signed field
            st.p3 = [0.0, t, flag(a_on), 0.0];
            st.s = Some(In::Shape);
            st.out = Some(out);
            self.stages.push(st);
        }
        2
    }

    /// The bevel's height map: a tent blur of the shape for Smooth, distance ramps for the chisel techniques.
    fn bevel_height(&mut self, bv: &Bevel, g: &BevelGeom) -> In {
        if bv.technique == BevelTechnique::Smooth {
            return self.conv(In::Shape, fx::tent_kernel(g.width));
        }
        let paint = match g.paint {
            BevelPaint::Outer => 0.0,
            BevelPaint::Both => 1.0,
            BevelPaint::Inner => 2.0,
        };
        let size = bv.size.max(1.0);
        let [din, dout] = self.bevel_fields(size);
        let soft = g.chisel_soft > 0.0;
        let h = self.push(stage(Kernel::MBevelH, Some(din), Some(dout), [paint, size, flag(soft), 0.0], 0));
        // Only emboss styles blur a Chisel Soft ramp, as in `effects::bevel_height`.
        if soft && g.paint == BevelPaint::Both { self.conv(h, fx::tent_kernel(g.chisel_soft)) } else { h }
    }

    /// The lighting field `k = n · L - sin(alt)` of a height map, before it is split into the
    /// highlight and shadow colours or multiplied by a region. A dedicated p1.w flag writes
    /// the signed field into a MAP32 temporary.
    fn bevel_light_field(&mut self, h: In, depth: f32, bv: &Bevel, light: &GlobalLight) -> In {
        let (angle, altitude) = if bv.use_global_light { (light.angle, light.altitude) } else { (bv.angle, bv.altitude) };
        let (sa, ca) = angle.to_radians().sin_cos();
        let (se, ce) = altitude.to_radians().sin_cos();
        let mut s = stage(Kernel::MBevelShade, Some(h), None, [ca * ce, -sa * ce, se, se], 1);
        s.p1 = [depth, 0.0, 0.0, -1.0]; // p1.w < 0: the signed-field generator
        self.push(s)
    }

    /// `h` with the Texture element's pattern luminance added.
    fn bevel_texture(&mut self, h: In, t: &BevelTexture, pat: &Pattern, unit: f32, anchor: (f64, f64)) -> In {
        // Texture element: adds luminance × depth / unit to the height.
        let pl = photocraft_compose::pattern::Placement::anchored(anchor, t.link, t.phase, t.scale, 0.0);
        let (origin, cs, inv) = pl.parts();
        let mut st = stage(Kernel::MBevelTex, Some(h), None, [t.depth / unit, flag(t.invert), 0.0, 0.0], 0);
        st.p3 = [origin.0 as f32, origin.1 as f32, cs.0 as f32, cs.1 as f32];
        st.p4 = [inv as f32, pat.width as f32, pat.height as f32, 0.0];
        st.pattern = Some(pat.clone());
        self.push(st)
    }

    /// Highlight and shadow shading of height map `h` into maps 0 and 1. Returns 2.
    fn bevel_shading(&mut self, h: In, bv: &Bevel, g: &BevelGeom, light: &GlobalLight) -> usize {
        let (angle, altitude) = if bv.use_global_light { (light.angle, light.altitude) } else { (bv.angle, bv.altitude) };
        let (sa, ca) = angle.to_radians().sin_cos();
        let (se, ce) = altitude.to_radians().sin_cos();
        let lut = contour_lut(&bv.gloss_contour).map(Arc::new);
        // Region for `fs_mbevelshade`: 0 inside, 1 outside, 2 emboss, 3 pillow emboss.
        let region = match g.paint {
            BevelPaint::Inner => 0.0,
            BevelPaint::Outer => 1.0,
            BevelPaint::Both if g.pillow => 3.0,
            BevelPaint::Both => 2.0,
        };
        let outer_chisel = g.paint == BevelPaint::Outer && bv.technique != BevelTechnique::Smooth;
        // A: the original `clip_emboss_exterior` shape gate with its unchanged `w - 1`
        // radius. Both colours read the same binary support from B, whose horizontal pass
        // also applies the original on_bevel test to the height at ±1. A still supplies
        // the original lighting gradients. This path is used when the lighting blend is
        // off, so no second exterior processing can run.
        let support = if self.rgb8 && rgb8_transition_shape(bv, g) {
            let r = g.width as i32 - 1;
            let column = self.push(stage(Kernel::MBevelH, Some(In::Shape), None, [0.0, 1.0, 0.0, r as f32], r));
            let mut sup = stage(Kernel::MBevelH, Some(column), Some(h), [1.0, 0.0, 0.0, r as f32], r);
            sup.p1[2] = 1.0; // the original on_bevel, on the unsoftened height in B
            Some(self.push(sup))
        } else {
            None
        };
        for (out, which) in [0.0, 1.0].into_iter().enumerate() {
            let mut s = stage(Kernel::MBevelShade, Some(h), support, [ca * ce, -sa * ce, se, se], 1);
            s.p1 = [g.depth, region, which, flag(lut.is_some())];
            s.p3 = [flag(outer_chisel), flag(support.is_some()), 0.0, 0.0];
            s.lut = lut.clone();
            s.s = Some(In::Shape);
            s.out = Some(out);
            self.stages.push(s);
        }
        2
    }

    /// Stroke stages, the outside band into map 0 and the inside band into map 1. Returns 2.
    pub(super) fn stroke(&mut self, st: &StrokeFx, shape: StrokeShape) -> usize {
        // Stroke bands: map 0 outside, map 1 inside.
        let (in_w, out_w) = stroke_widths(st);
        if out_w > 0.0 {
            // Narrow strokes keep the fitted chamfer, wide ones the exact transform (#3646);
            // the CPU picks the same field by the same width (`stroke_outside_exact`).
            let kind = match (matches!(shape, StrokeShape::VectorOutline), fx::stroke_outside_exact(out_w)) {
                (true, true) => FieldKind::StrokeOutsideVector,
                (true, false) => FieldKind::StrokeOutsideVectorChamfer,
                (false, true) => FieldKind::StrokeOutsideExact,
                (false, false) => FieldKind::StrokeOutside,
            };
            self.stroke_band(kind, out_w, 0);
            // In this outside-only stack map 1 is free. Resolve chooses
            // between the two bands using the original backdrop.
            if self.rgb8 && matches!(shape, StrokeShape::Raster) && in_w == 0.0 {
                let mut bytes = stage(Kernel::MStroke, Some(In::Field(kind)), None, [out_w, 1.0, 0.0, 0.0], 0);
                bytes.out = Some(1);
                self.stages.push(bytes);
            }
        }
        if in_w > 0.0 {
            let kind = if matches!(shape, StrokeShape::Raster) { FieldKind::StrokeInsideRaster } else { FieldKind::StrokeInside };
            self.stroke_band(kind, in_w, 1);
        }
        2
    }

    /// One stroke band of `width` from distance field `kind` into map `out`.
    fn stroke_band(&mut self, kind: FieldKind, width: f32, out: usize) {
        let d = self.field(kind, width);
        let mut s = stage(Kernel::MStroke, Some(d), None, [width, 0.0, 0.0, 0.0], 0);
        s.out = Some(out);
        self.stages.push(s);
    }

    /// A hash of the built stages and fields that keys the compiled program (never 0).
    pub(super) fn key(&self, maps: usize) -> u64 {
        let mut h = std::collections::hash_map::DefaultHasher::new();
        for s in &self.stages {
            (format!("{:?}", s.kernel), s.a, s.b, s.s, s.radius, s.out).hash(&mut h);
            for v in s.p0.iter().chain(&s.p1).chain(&s.p3).chain(&s.p4) {
                v.to_bits().hash(&mut h);
            }
            if let Some(p) = &s.pattern {
                (&p.id, &p.name, p.width, p.height).hash(&mut h);
                for (c, t) in p.surface.tiles() {
                    (c.tx, c.ty, Arc::as_ptr(t) as usize).hash(&mut h);
                }
            }
            if let Some(l) = &s.lut {
                for v in l.iter() {
                    v.to_bits().hash(&mut h);
                }
            }
        }
        (maps, &self.fields, self.rgb8).hash(&mut h);
        h.finish() | 1
    }
}
