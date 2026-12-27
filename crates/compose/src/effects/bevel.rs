use super::blur::{blend_height_axes, blend_lighting_axes, tent};
use super::distance::{INSIDE_EPS, bevel_dists, par_fill, par_units};
use super::paint::{apply_lut, bevel_contour_lut, contour_lut, lut_at, offset, satin_lut};
use super::{Bevel, BevelStyle, BevelTechnique, GlobalLight, MAX_REACH, Map, Pattern, Placement, PreparedPatterns, Rect};

/// Where a bevel's maps paint: inside the shape (with the layer), outside it (onto the
/// backdrop), or both (emboss styles: maps 0–1 inside, 2–3 outside).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum BevelPaint {
    Inner,
    Outer,
    Both,
}

/// Height below which an outer bevel pixel counts as off the bevel (beyond the blur's reach):
/// above float noise of the running-sum blur (~3e-7), far below anything that shades.
pub const BEVEL_H_EPS: f32 = 1e-5;

/// Bevel geometry shared by the CPU maps and the GPU programs.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct BevelGeom {
    pub paint: BevelPaint,
    /// Box width of the smooth height blur (size; half the size, rounded up, for emboss styles).
    pub width: f32,
    /// Height-map gradient scale: depth × width (smooth) or depth × size (chisel), signed by
    /// direction.
    pub depth: f32,
    /// Pillow emboss: the outside slopes face the other way.
    pub pillow: bool,
    /// Chisel Soft: extra tent width over the chiselled height map.
    pub chisel_soft: f32,
}

pub fn bevel_geom(b: &Bevel) -> BevelGeom {
    let size = b.size.max(1.0);
    let emboss = matches!(b.style, BevelStyle::Emboss | BevelStyle::PillowEmboss);
    let paint = match b.style {
        BevelStyle::OuterBevel => BevelPaint::Outer,
        BevelStyle::Emboss | BevelStyle::PillowEmboss => BevelPaint::Both,
        BevelStyle::InnerBevel | BevelStyle::StrokeEmboss => BevelPaint::Inner,
    };
    // Emboss styles straddle the edge with half the size, rounded up to whole pixels: a 41 px
    // emboss blurs over 21 (psd-tools layer_effects: 20.5 left narrow letter parts up to
    // 5.7/255 dark, 21 is within 2.2).
    let width = if emboss { (size / 2.0).ceil() } else { size };
    let smooth = b.technique == BevelTechnique::Smooth;
    let sign = if b.up { 1.0 } else { -1.0 };
    BevelGeom {
        paint,
        width,
        // A bevel rises `depth × width / 2` px: Smooth with a slope falling from `depth` at the
        // edge (the tent), a chisel with the constant slope of its ramp (see `bevel_chisel_h`).
        depth: b.depth * if smooth { width } else { size / 2.0 } * sign,
        pillow: b.style == BevelStyle::PillowEmboss,
        chisel_soft: if b.technique == BevelTechnique::ChiselSoft { (size / 4.0).max(1.0) } else { 0.0 },
    }
}

/// Bevel height map in `0..=1`. Smooth: the shape blurred by two box passes of the bevel
/// width. Chisel: linear ramps of the distance to the edge (size wide; emboss styles straddle the
/// edge), slightly blurred for Chisel Soft. The distance puts the edge by the anti-aliased
/// coverage of its pixels ([`bevel_dist_inside`]), so a facet is planar at any angle. Soften blurs
/// the result.
fn bevel_height(shape: &Map, b: &Bevel, g: &BevelGeom, tex: &TextureCtx, patterns: &PreparedPatterns<'_>, t: f32) -> Map {
    let size = b.size.max(1.0);
    let mut h = if b.technique == BevelTechnique::Smooth {
        let mut h = shape.clone();
        if t > 0.0 {
            // Only the target domain takes the interpolated height: its soften is
            // already part of that per-row blend. The original order (height, then
            // contour/texture, then a final soften) stays exactly for t=0.
            blend_height_axes(&mut h, g.width, b.soften, t, g.width);
        } else {
            tent(&mut h, g.width);
        }
        h
    } else {
        let [din, dout] = bevel_dists(shape, size);
        let soft = g.chisel_soft > 0.0;
        let w = shape.w;
        let v = par_fill(w, shape.h, 0.0, |y, row| {
            for (x, o) in row.iter_mut().enumerate() {
                let i = y * w + x;
                *o = bevel_chisel_h(g.paint, size, din[i], dout[i], soft);
            }
        });
        let mut h = Map { w, h: shape.h, v };
        // Inner and outer Chisel Soft are not blurred in Photoshop (their facets equal Chisel
        // Hard's across a straight edge); emboss styles keep the blur until measured.
        if soft && g.paint == BevelPaint::Both {
            tent(&mut h, g.chisel_soft);
        }
        h
    };
    // Contour element: the height profile through the contour.
    if let Some(c) = &b.contour {
        h = apply_lut(h, Some(bevel_contour_lut(c)));
    }
    // Texture element: the pattern's luminance as extra height, scaled so a full-contrast step
    // at 100 % depth slopes like the bevel at its depth.
    if let Some(t) = &b.texture
        && let Some(tile) = patterns.get(&t.id, &t.name)
    {
        let unit = if b.depth.abs() > 1e-6 { (g.depth / b.depth).abs().max(1e-3) } else { g.width.max(1.0) };
        let place = Placement::anchored(tex.anchor, t.link, t.phase, t.scale, 0.0);
        let k = t.depth / unit;
        let (x0, y0) = (tex.rect.x0, tex.rect.y0);
        let w = h.w;
        par_units(
            h.v.len(),
            &mut h.v,
            w,
            &mut [] as &mut [()],
            0,
            || (),
            |_, y, row, _| {
                for (x, o) in row.iter_mut().enumerate() {
                    let p = tile.sample_area(&place, f64::from(x0 + x as i32) + 0.5, f64::from(y0 + y as i32) + 0.5);
                    let l = (0.299 * p[0] + 0.587 * p[1] + 0.114 * p[2]) * p[3];
                    *o += k * if t.invert { 1.0 - l } else { l };
                }
            },
        );
    }
    if b.soften >= 1.0 && t == 0.0 {
        tent(&mut h, b.soften);
    }
    h
}

/// Where a bevel texture tiles: the maps' rectangle, the document's patterns and the linked
/// origin (the effects reference point, else the layer's top-left).
pub struct TextureCtx<'a> {
    pub rect: Rect,
    pub patterns: &'a [Pattern],
    pub anchor: (f64, f64),
}

/// Chiselled height from the inside / outside distances (keep in sync with `fs_mbevelh`).
///
/// Photoshop 27.11, measured across straight edges (sizes 10 and 20, depth 100 and 300): a chisel
/// facet has the constant slope `depth × size / (2 (size + 1))`, i.e. one height step of
/// `1 / (size + 1)` per pixel at the `depth × size / 2` scale of [`bevel_geom`]. Inner Hard's ramp
/// runs from half a pixel beyond the edge to `size + ½` (the facet is flat right up to the edge
/// pixel); Inner Soft starts a pixel further out, so its edge pixel is steeper; Outer Hard ends a
/// pixel further out. All within 1 level of Photoshop on those profiles.
pub fn bevel_chisel_h(paint: BevelPaint, size: f32, din: f32, dout: f32, soft: bool) -> f32 {
    let ramp = size + 1.0;
    match paint {
        BevelPaint::Outer if !soft => {
            let top = (size + 2.0) / ramp;
            if dout > 0.0 { ((size + 1.5 - dout) / ramp).clamp(0.0, top) } else { top }
        }
        // Outer Soft: Outer Hard's ramp a pixel shorter, with a steeper edge pixel.
        BevelPaint::Outer => {
            if dout > 0.0 {
                1.0 - ((dout + 0.5) / ramp).clamp(0.0, 1.0)
            } else {
                (size + 2.0) / ramp
            }
        }
        BevelPaint::Both => {
            let half = size / 2.0 + 0.5;
            if din > 0.0 { 0.5 + 0.5 * (din / half).clamp(0.0, 1.0) } else { 0.5 - 0.5 * (dout / half).clamp(0.0, 1.0) }
        }
        BevelPaint::Inner if soft => {
            if din > 0.0 {
                ((din + 1.5) / ramp).clamp(0.0, (size + 2.0) / ramp)
            } else {
                0.0
            }
        }
        BevelPaint::Inner => {
            if din > 0.0 {
                ((din + 0.5) / ramp).clamp(0.0, 1.0)
            } else {
                0.0
            }
        }
    }
}

/// The ONLY height width for high-angle lighting: the original geometry's
/// integer `w=ceil(max(size,1)/2)` (Q2 render-side quantisation). Integer
/// anchors keep the original `g.width`; no fractional width or adjacent-kernel
/// mixing is used. Soften has its own independent continuous kernel in `blur`.
pub(super) fn height_width(b: &Bevel) -> f32 {
    (b.size.max(1.0) / 2.0).ceil().max(1.0)
}

/// The plain RGB8 smooth emboss whose exterior the compositor bounds by the original
/// coverage. One shared eligibility check, so the whole-window height and the
/// signed-lighting soften cannot reach an unverified domain.
/// Keep in sync with the GPU's `bevel_shading`.
pub(super) fn rgb8_emboss_exterior(shape: &Map, b: &Bevel) -> Option<f32> {
    let width = bevel_geom(b).width;
    (!shape.v.is_empty()
        && b.style == BevelStyle::Emboss
        && b.technique == BevelTechnique::Smooth
        && matches!(b.gloss_contour, super::Contour::Linear)
        && !b.gloss_anti_alias
        && b.contour.is_none()
        && b.texture.is_none()
        && width > 2.0
        && width % 2.0 == 0.0
        && b.size.fract() == 0.0
        && b.soften.fract() == 0.0
        && b.soften >= 0.0
        && b.size + b.soften <= MAX_REACH
        && (0.0..=10.0).contains(&b.depth))
    .then_some(width)
}

/// Continuous high-angle lighting blend, decided separately from the exterior
/// clip. The height uses the original INTEGER width `w=ceil(max(size,1)/2)`;
/// the physical partition therefore uses `m=|depth|(1-1/(2w))`: at
/// `cot(alt)=1` (45 deg) the steep facet is still brightest; at
/// `cot_c=m/(sqrt(1+m^2)+1)` the steep facet first turns darker than a flat
/// face at every azimuth. The SOFTEN kernel keeps its own independent
/// fractional effective width `x=max(1,soften)` (see `blend_lighting_axes`),
/// so no fractional width is used for the height. A smooth weight with zero
/// first derivative at both ends interpolates between them. `t=0` keeps the
/// original height-soften path and `t=1` the single signed-lighting field; no
/// hard switch, no fitted constant, and no dependence on any asset or test
/// value. Real RGB8 context, legal finite parameters and a continuous
/// conservative support bound are required.
pub(super) fn whole_window_blend(shape: &Map, b: &Bevel, fx_rgb8: bool, altitude: f32) -> f32 {
    if !fx_rgb8
        || shape.v.is_empty()
        || b.style != BevelStyle::Emboss
        || b.technique != BevelTechnique::Smooth
        || !matches!(b.gloss_contour, super::Contour::Linear)
        || b.gloss_anti_alias
        || b.contour.is_some()
        || b.texture.is_some()
        || !altitude.is_finite()
        || !(0.0..=90.0).contains(&altitude)
        || b.depth == 0.0
        || !b.depth.is_finite()
        || !b.size.is_finite()
        || !b.soften.is_finite()
        || b.soften < 0.0
        || b.size + b.soften > MAX_REACH
        || !(0.0..=10.0).contains(&b.depth)
    {
        return 0.0;
    }
    let w = height_width(b);
    let m = b.depth.abs() * (1.0 - 1.0 / (2.0 * w));
    if m <= 0.0 {
        return 0.0;
    }
    // 90 deg is a legal endpoint: cot(90)=0, the same full blend as the limit
    // from below. Only a negative (illegal) tangent keeps the original path.
    let tan_alt = altitude.to_radians().tan();
    // tan(90 deg) is a large negative f32 value; use the exact degree endpoint
    // and clamp the cotangent to the legal non-negative range. No epsilon on
    // the parameters, only the geometric identity cot(90 deg)=0.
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
    let t = ((1.0 - cot) / (1.0 - cot_c)).clamp(0.0, 1.0);
    let t = t * t * (3.0 - 2.0 * t);
    // Continuous conservative support bound (RADII only, no full kernel):
    // old height <= size/2+1, old soften <= s+1, post-soften <= s, +1 normal
    // => reach <= size/2+2s+3; margin=size+s+2 => slack >= size/2-s-1.
    // Fade smoothly over the last pixel of slack; margin and the original
    // exterior clip are unchanged.
    let slack = b.size / 2.0 - b.soften - 1.0;
    let u = slack.clamp(0.0, 1.0);
    let fade = u * u * (3.0 - 2.0 * u);
    // Small widths have no measured whole-window geometry; the original
    // smoothstep(x-2,0,1) is equivalent to smoothstep(size-4,0,1) on the
    // continuous size, so keep it continuous (never a ceil jump).
    let small = (b.size - 4.0).clamp(0.0, 1.0);
    let small = small * small * (3.0 - 2.0 * small);
    t * fade * small
}

/// Shared exterior support on one axis: a binary square of radius `r=w-1`.
fn exterior_mark(n: usize, r: usize, covered: impl Fn(usize) -> bool) -> impl Iterator<Item = bool> {
    let mut end = 0;
    (0..n + r)
        .map(move |i| {
            if i < n && covered(i) {
                end = i + 2 * r + 1;
            }
            i < end
        })
        .skip(r)
}

/// Exterior attenuation for the lighting path, used only when the original
/// clip is OFF and `t>0`. Only `shape==0` exterior pixels are touched;
/// faint covered pixels keep their original lighting. With one width `w`
/// there is only one binary support `B_w`, so the factor is
/// `(1-t)+t*B_w` and no second radius or packed marks are needed.
pub(super) fn attenuate_lighting_exterior(shape: &Map, w: f32, t: f32, maps: &mut [Map]) {
    let r = (w as usize).saturating_sub(1);
    let (wd, h) = (shape.w, shape.h);
    let columns = par_fill(h, wd, false, |x0, column| {
        for (v, hit) in column.iter_mut().zip(exterior_mark(h, r, |y| shape.v[y * wd + x0] != 0.0)) {
            *v = hit;
        }
    });
    let (hi_map, sh_map) = maps.split_at_mut(1);
    par_units(
        shape.v.len(),
        &mut hi_map[0].v,
        wd,
        &mut sh_map[0].v,
        wd,
        || (),
        |_, y, hi, sh| {
            for (x, hit) in exterior_mark(wd, r, |x| columns[x * h + y]).enumerate() {
                if shape.v[y * wd + x] == 0.0 {
                    let keep = (1.0 - t) + t * f32::from(u8::from(hit));
                    hi[x] *= keep;
                    sh[x] *= keep;
                }
            }
        },
    );
}

/// An unsoftened, whole-window tent has positive taps exactly at |i| < width on each
/// axis. Its height is zero exactly when that square contains no source coverage.
/// Inside that support the original lighting determines the intensity.
/// Keep the eligibility and support in sync with the GPU's `bevel_shading`.
pub(super) fn clip_emboss_exterior(shape: &Map, b: &Bevel, maps: &mut [Map]) {
    let Some(width) = rgb8_emboss_exterior(shape, b) else { return };

    let [hi, sh] = maps else { return };
    let (w, h, r) = (shape.w, shape.h, width as usize - 1);
    let columns = par_fill(h, w, false, |x, column| {
        for (v, hit) in column.iter_mut().zip(exterior_mark(h, r, |y| shape.v[y * w + x] != 0.0)) {
            *v = hit;
        }
    });
    par_units(
        shape.v.len(),
        &mut hi.v,
        w,
        &mut sh.v,
        w,
        || (),
        |_, y, hi, sh| {
            for (x, hit) in exterior_mark(w, r, |x| columns[x * h + y]).enumerate() {
                if !hit && shape.v[y * w + x] == 0.0 {
                    hi[x] = 0.0;
                    sh[x] = 0.0;
                }
            }
        },
    );
}

/// `n · light − sin(altitude)` over the height map: the signed value both colours
/// split, before any region or alpha weighting.
fn signed_lighting(hmap: &Map, depth: f32, light_v: [f32; 3], se: f32) -> Map {
    let v = par_fill(hmap.w, hmap.h, 0.0, |y, row| {
        let y = y as i64;
        for x in 0..hmap.w as i64 {
            let gx = (hmap.get(x + 1, y) - hmap.get(x - 1, y)) * 0.5 * depth;
            let gy = (hmap.get(x, y + 1) - hmap.get(x, y - 1)) * 0.5 * depth;
            let n = [-gx, -gy, 1.0];
            let len = (n[0] * n[0] + n[1] * n[1] + 1.0).sqrt();
            row[x as usize] = (n[0] * light_v[0] + n[1] * light_v[1] + n[2] * light_v[2]) / len - se;
        }
    });
    Map { w: hmap.w, h: hmap.h, v }
}

/// Bevel highlight and shadow maps: `[hi, sh]` (inner or outer) or `[hi, sh, hi_out, sh_out]`
/// (emboss styles). `t` is the document's continuous whole-window blend; without it
/// the height keeps its original soften and the signed field is not built.
pub(super) fn bevel_maps(shape: &Map, b: &Bevel, light: &GlobalLight, tex: &TextureCtx, patterns: &PreparedPatterns<'_>) -> (Vec<Map>, BevelPaint) {
    bevel_maps_with(shape, b, light, tex, patterns, 0.0)
}

/// [`bevel_maps`] with the document's continuous whole-window blend. Only
/// `build_maps_prepared` supplies a nonzero `t`, from its real `fx_rgb8` context.
/// Each of the two separable passes interpolates between the original kernel and
/// the whole-window kernel of the same width, so `t=0` reproduces the original
/// height-soften path and `t=1` the whole-window height + signed-lighting path.
/// The 2D intermediate is an interpolation of kernel paths, NOT a blend of two
/// full renders: one height map and one signed field, each built once.
pub(super) fn bevel_maps_with(
    shape: &Map,
    b: &Bevel,
    light: &GlobalLight,
    tex: &TextureCtx,
    patterns: &PreparedPatterns<'_>,
    t: f32,
) -> (Vec<Map>, BevelPaint) {
    let g = bevel_geom(b);
    let hmap = bevel_height(shape, b, &g, tex, patterns, t);
    let (angle, altitude) = if b.use_global_light { (light.angle, light.altitude) } else { (b.angle, b.altitude) };
    let (sa, ca) = angle.to_radians().sin_cos();
    let (se, ce) = altitude.to_radians().sin_cos();
    let light_v = [ca * ce, -sa * ce, se];
    // Region: 0 = inside (× the shape's alpha), 1 = under the layer's edge and outside.
    // A pixel is on the bevel where its height is raised. Emboss styles also shade the last pixel
    // past the blur's reach (a raised 4-neighbour: it still slopes; psd-tools layer_effects'
    // emboss shadow runs one row past it), outer bevels don't (Photoshop oracle
    // bevel-outer-smooth).
    // Outer chisel bevels too: the pixel where their ramp reaches zero still slopes (Photoshop
    // 27.11 shades it, half strength, at `size + 1½` px out).
    let reach_past = g.paint == BevelPaint::Both || (g.paint == BevelPaint::Outer && b.technique != BevelTechnique::Smooth);
    let on_bevel = |x: i64, y: i64| {
        hmap.get(x, y) > BEVEL_H_EPS || (reach_past && [(1, 0), (-1, 0), (0, 1), (0, -1)].iter().any(|(dx, dy)| hmap.get(x + dx, y + dy) > BEVEL_H_EPS))
    };
    // The gloss contour remaps the shading `n · light` before it splits into highlight (above a
    // flat face's own, unmapped `sin(altitude)`) and shadow (below it). Applied to the highlight
    // and shadow amounts instead, a contour that starts high (Rolling Slope - Descending) lit
    // every pixel the light missed (#7360). With the mapped `lut(sin(altitude))` as the neutral,
    // a high light washed out whole faces: at altitude 69 that contour maps the flat 0.93 to
    // 0.16, so every slope above 0.16 took the full highlight where Photoshop only glints where
    // the shading nears 0. A contour that moves the flat shading lights or darkens the flat face
    // too, as Photoshop does (oracles bevel-inner-gloss-ramp-peak / -double-ring-aa: faces at
    // the full highlight and a 0.69 shadow). The Linear contour changes nothing either way.
    let gloss = contour_lut(&b.gloss_contour);
    // One signed lighting field for the whole-window domain: `n · light − sin(alt)`,
    // softened exactly once (or left alone at t=0) before either colour splits or any
    // region weighting. The inner and outside halves of a non-pillow emboss use the
    // same depth sign, so they share this one field; the original per-pixel shading
    // stays for t=0. No clone or second convolution inside `shade_into`.
    let k = (t > 0.0).then(|| {
        // The original `g.depth` is the normal's gradient scale for all t;
        // no separate effective-width scale, so no width-dependent switch.
        let mut k = signed_lighting(&hmap, g.depth, light_v, se);
        blend_lighting_axes(&mut k, t, b.soften.max(1.0));
        k
    });
    let shade_into = |depth: f32, region_kind: u8| -> (Map, Map) {
        let (mut hi, mut sh) = (Map::new(shape.w, shape.h, 0.0), Map::new(shape.w, shape.h, 0.0));
        // Rows on threads: every pixel reads only `hmap`, `shape` (and, in the
        // target domain, the one signed field). Same arithmetic for both branches.
        par_units(
            hi.v.len(),
            &mut hi.v,
            shape.w,
            &mut sh.v,
            shape.w,
            || (),
            |_, y, hi_row, sh_row| {
                let y = y as i64;
                for x in 0..shape.w as i64 {
                    let i = y as usize * shape.w + x as usize;
                    let region = if region_kind == 0 { shape.v[i] } else { f32::from(shape.v[i] < 1.0 - INSIDE_EPS && on_bevel(x, y)) };
                    let k = if let Some(k) = &k {
                        k.v[i]
                    } else {
                        let gx = (hmap.get(x + 1, y) - hmap.get(x - 1, y)) * 0.5 * depth;
                        let gy = (hmap.get(x, y + 1) - hmap.get(x, y - 1)) * 0.5 * depth;
                        let n = [-gx, -gy, 1.0];
                        let len = (n[0] * n[0] + n[1] * n[1] + 1.0).sqrt();
                        let shade = (n[0] * light_v[0] + n[1] * light_v[1] + n[2] * light_v[2]) / len;
                        gloss.as_ref().map_or(shade, |l| lut_at(l, shade)) - se
                    };
                    if k > 0.0 {
                        hi_row[x as usize] = (k / (1.0 - se).max(1e-3)).clamp(0.0, 1.0) * region;
                    } else {
                        sh_row[x as usize] = (-k / se.max(1e-3)).clamp(0.0, 1.0) * region;
                    }
                }
            },
        );
        (hi, sh)
    };
    let maps = match g.paint {
        BevelPaint::Inner | BevelPaint::Outer => {
            let (hi, sh) = shade_into(g.depth, u8::from(g.paint == BevelPaint::Outer));
            vec![hi, sh]
        }
        BevelPaint::Both => {
            // One map per colour over the whole bevel: the inside half where the shape is (× its
            // alpha), the outside half (pillow: facing the other way) for the rest of each pixel.
            // A 1 % edge pixel of a pillow emboss takes the outside shading (Photoshop oracle
            // bevel-pillow-smooth), a 75 % one of an emboss mostly the inside (layer_effects).
            let (hi, sh) = shade_into(g.depth, 0);
            let (ho, so) = shade_into(if g.pillow { -g.depth } else { g.depth }, 1);
            let mix = |a: Map, b: Map| -> Map {
                let v = par_fill(a.w, a.h, 0.0, |y, row| {
                    for (x, o) in row.iter_mut().enumerate() {
                        let i = y * a.w + x;
                        let (x, y, s) = (a.v[i], b.v[i], shape.v[i]);
                        *o = if s > INSIDE_EPS { x } else { 0.0 } + y * (1.0 - s.min(1.0));
                    }
                });
                Map { w: a.w, h: a.h, v }
            };
            vec![mix(hi, ho), mix(sh, so)]
        }
    };
    (maps, g.paint)
}

/// The distance the two satin copies are offset by. Photoshop draws Distance 0 as 1 px (an
/// edge band of 2/size, measured in Photoshop 27.11), not as two copies cancelling out.
pub fn satin_distance(s: &photocraft_doc::effects::Satin) -> f32 {
    s.distance.max(1.0)
}

pub(super) fn satin_map(shape: &Map, s: &photocraft_doc::effects::Satin) -> Map {
    let (dx, dy) = offset(s.angle, satin_distance(s));
    // #14984: an Anti-aliased Satin takes both copies from the shape a third of a pixel towards
    // the top-left (`satin_aa_shift`): the pattern moves, its Distance does not. The final clip
    // below stays on the layer's own shape.
    let aa = super::paint::satin_aa_shift(s.anti_alias, &s.contour, s.size);
    let mut a = shape.shifted(dx + aa, dy + aa, 0.0);
    let mut b = shape.shifted(-dx + aa, -dy + aa, 0.0);
    if s.size == 1.0 {
        // #14983: the measured edge has one quarter-strength pixel on either side.
        super::blur::size_one_blur(&mut a);
        super::blur::size_one_blur(&mut b);
    } else {
        // Two box passes of the satin size (fitted: 0.2 % mean error on psd-tools layer_effects).
        tent(&mut a, s.size);
        tent(&mut b, s.size);
    }
    let m = Map { w: shape.w, h: shape.h, v: a.v.iter().zip(&b.v).map(|(x, y)| (x - y).abs()).collect() };
    let mut m = apply_lut(m, satin_lut(&s.contour));
    if s.invert {
        // #14981: Photoshop inverts after the contour, so Invert is the exact opposite of the same Satin without it.
        m = m.map(|v| 1.0 - v);
    }
    for (v, a) in m.v.iter_mut().zip(&shape.v) {
        *v *= a;
    }
    m
}
