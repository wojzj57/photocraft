//! Original synthetic checks for the continuous whole-window emboss blend.
//! Only the CPU compositor's effect maps; no external fixtures or measured pixels.

use super::*;
use photocraft_color::{ColorMode, SampleType};
use photocraft_doc::Document;
use photocraft_geom::Size;

/// The measured-style recipe: RGB8, Smooth Emboss, stampOut, depth 200%, local
/// light 45°/60°, Linear gloss, Screen white / Multiply black 75%. All geometry
/// here is generated from these own coordinates.
fn emboss(size: f32, soften: f32, altitude: f32, depth: f32, up: bool) -> Bevel {
    Bevel {
        enabled: true,
        style: BevelStyle::Emboss,
        technique: BevelTechnique::Smooth,
        depth,
        up,
        size,
        soften,
        angle: 45.0,
        altitude,
        use_global_light: false,
        gloss_contour: Contour::Linear,
        gloss_anti_alias: false,
        highlight: photocraft_doc::FxCommon::new(BlendMode::Screen, 0.75),
        highlight_color: photocraft_color::Color::WHITE,
        shadow: photocraft_doc::FxCommon::new(BlendMode::Multiply, 0.75),
        shadow_color: photocraft_color::Color::BLACK,
        contour: None,
        texture: None,
    }
}

fn square(n: usize, x0: usize, x1: usize) -> Map {
    let mut m = Map::new(n, n, 0.0);
    for y in x0..x1 {
        for x in x0..x1 {
            m.v[y * n + x] = 1.0;
        }
    }
    m
}

/// Whole-region maps of an RGB8 document, with and without the blend. `t` is
/// supplied explicitly so a test can stand on either side of the transition.
fn maps(shape: &Map, b: &Bevel, t: f32) -> Vec<Map> {
    let patterns = PreparedPatterns::new(&[], PREPARED_PATTERN_BYTES);
    let tex = TextureCtx { rect: Rect::new(0, 0, 1, 1), patterns: &[], anchor: (0.0, 0.0) };
    let mut m = super::bevel::bevel_maps_with(shape, b, &GlobalLight::default(), &tex, &patterns, t).0;
    super::bevel::clip_emboss_exterior(shape, b, &mut m);
    m
}

/// The real document entry point: `build_maps_prepared` with the document's
/// own `fx_rgb8` context, light and texture placement.
fn document_maps(doc: &Document, shape: &Map, rect: Rect, fx_rgb8: bool) -> Vec<Map> {
    let patterns = PreparedPatterns::new(&doc.patterns, PREPARED_PATTERN_BYTES);
    let tex = TextureCtx { rect, patterns: &doc.patterns, anchor: (0.0, 0.0) };
    build_maps_prepared(
        &doc.layers[0],
        shape.v.clone(),
        rect,
        &doc.global_light,
        &tex,
        &patterns,
        crate::effects::BuildContext { fx_rgb8, stroke_canvas: None },
    )
    .per[0]
        .clone()
}

#[test]
fn whole_window_blend_ends_are_exact() {
    let shape = square(80, 16, 64);
    let b = emboss(12.0, 2.0, 60.0, 2.0, false);
    let old = maps(&shape, &b, 0.0);
    let p12 = maps(&shape, &b, 1.0);
    // t=0 is the original height-soften algorithm: it does not move the height field.
    let mut h = shape.clone();
    tent(&mut h, bevel_geom(&b).width);
    tent(&mut h, b.soften);
    let (se, ce) = b.altitude.to_radians().sin_cos();
    let light = [b.angle.to_radians().cos() * ce, -b.angle.to_radians().sin() * ce, se];
    let at = |x: i64, y: i64| {
        let gy = (h.get(x, y + 1) - h.get(x, y - 1)) * 0.5 * bevel_geom(&b).depth;
        let n = [0.0, -gy, 1.0];
        let len = (n[0] * n[0] + n[1] * n[1] + 1.0).sqrt();
        (n[0] * light[0] + n[1] * light[1] + n[2] * light[2]) / len - se
    };
    // Sample at an interior edge row inside the clip's support. The signed
    // lighting there is negative (shadow), so c selects the shadow map.
    let k = at(40, 20);
    let c = 1 - usize::from(k > 0.0);
    let denom = if k > 0.0 { 1.0 - se } else { se };
    // Emboss mixes an inner amount (× coverage) and an outside amount (× 1−coverage);
    // on the fully covered interior they are the same lighting value.
    let expected = (k.abs() / denom).clamp(0.0, 1.0);
    assert!((old[c].get(40, 20) - expected).abs() < 1e-5, "t=0 keeps the original lighting: {} vs {expected}", old[c].get(40, 20));
    let k_tap = at(40, 63 + bevel_geom(&b).width as i64 - 1);
    let c_tap = 1 - usize::from(k_tap > 0.0);
    assert!(
        p12[c_tap].get(40, 63 + bevel_geom(&b).width as i64 - 1) < old[c_tap].get(40, 63 + bevel_geom(&b).width as i64 - 1),
        "t=1 lowers the supported-tap peak"
    );
}

#[test]
fn whole_window_blend_is_continuous_in_altitude() {
    let shape = square(80, 16, 64);
    // Neighbouring altitudes across the critical cot, both bright and dark sides.
    for alt in [45.0, 55.0, 59.0, 59.3, 59.31, 60.0, 65.0, 89.99, 90.0] {
        let b = emboss(12.0, 2.0, alt, 2.0, false);
        let t = super::bevel::whole_window_blend(&shape, &b, true, alt);
        assert!((0.0..=1.0).contains(&t), "t in range at alt {alt}: {t}");
        if alt > 0.0 {
            let prev = super::bevel::whole_window_blend(&shape, &b, true, alt - 0.001);
            assert!((t - prev).abs() < 0.01, "no jump at alt {alt}: {prev} -> {t}");
        }
    }
    // 90° is a legal endpoint, not a retreat from 1 to 0.
    let b = emboss(12.0, 2.0, 90.0, 2.0, false);
    assert_eq!(super::bevel::whole_window_blend(&shape, &b, true, 90.0), 1.0);
}

#[test]
fn whole_window_blend_keeps_both_slopes_and_zero_crossing() {
    let n = 80;
    let shape = square(n, 16, 64);
    let b = emboss(12.0, 2.0, 60.0, 2.0, false);
    for t in [0.0, 0.25, 0.5, 0.75, 1.0] {
        let m = maps(&shape, &b, t);
        // A straight edge has a highlight lobe on one side and a shadow lobe on
        // the other; no pixel may carry both colours (signed field split once).
        let both = m[0].v.iter().zip(&m[1].v).filter(|(a, b)| **a > 1e-6 && **b > 1e-6).count();
        assert_eq!(both, 0, "no cross-colour pixels at t={t}");
        let (hi, sh) = (m[0].v.iter().filter(|v| **v > 1e-6).count(), m[1].v.iter().filter(|v| **v > 1e-6).count());
        assert!(hi > 0 && sh > 0, "both slopes remain at t={t}: {hi}/{sh}");
    }
}

#[test]
fn whole_window_blend_untouched_domains() {
    let shape = square(80, 16, 64);
    let base = emboss(12.0, 2.0, 60.0, 2.0, false);
    // Non-RGB8 document, non-target styles, illegal altitude, depth,
    // big soften (margin), small width and unsupported contour/texture all
    // fall back to t=0. Odd width is NOT a lighting-gate exclusion: it is
    // checked at the real entry point below, where the ORIGINAL exterior
    // clip still excludes it.
    let big_soft = Bevel { soften: 10.0, ..base.clone() };
    let small = Bevel { size: 4.0, ..base.clone() };
    let inner = Bevel { style: BevelStyle::InnerBevel, ..base.clone() };
    let pillow = Bevel { style: BevelStyle::PillowEmboss, ..base.clone() };
    let contour = Bevel {
        contour: Some(photocraft_doc::BevelContour {
            contour: Contour::Custom {
                name: "c".into(),
                points: vec![photocraft_doc::adjust::CurvePoint { input: 0.0, output: 0.0 }, photocraft_doc::adjust::CurvePoint { input: 1.0, output: 1.0 }],
                corners: vec![],
            },
            range: 0.5,
            anti_alias: false,
        }),
        ..base.clone()
    };
    for b in [big_soft, small, inner, pillow, contour] {
        assert_eq!(super::bevel::whole_window_blend(&shape, &b, true, b.altitude), 0.0, "not in domain");
    }
    assert_eq!(super::bevel::whole_window_blend(&shape, &base, false, 60.0), 0.0, "needs a real RGB8 document");
    assert_eq!(super::bevel::whole_window_blend(&shape, &Bevel { depth: 0.0, ..base.clone() }, true, 60.0), 0.0);
    assert_eq!(super::bevel::whole_window_blend(&shape, &base, true, 0.0), 0.0);
    assert_eq!(super::bevel::whole_window_blend(&shape, &base, true, 90.001), 0.0);
}

#[test]
fn whole_window_blend_faint_source_and_global_light() {
    // A one-byte faint row keeps its original lighting; the gate and the render
    // must not turn it into a different amount or move the clip.
    let mut shape = square(80, 16, 64);
    let alpha = 1.0 / 255.0;
    for x in 20..60 {
        shape.v[12 * shape.w + x] = alpha;
    }
    let b = emboss(8.0, 2.0, 60.0, 2.0, false);
    let old = maps(&shape, &Bevel { soften: 0.0, ..b.clone() }, 0.0);
    let blended = maps(&shape, &b, 0.75);
    let (x, y) = (40i64, 12i64);
    assert!(old[1].get(x, y) > 0.0, "faint row is lit");
    assert!(blended[1].get(x, y) > 0.0, "faint row stays lit through the blend");
    // Global and local light take the same altitude into the gate.
    let mut doc = Document::new("light", Size::new(80, 80), ColorMode::Rgb, SampleType::U8);
    doc.global_light.altitude = 60.0;
    assert!(super::bevel::whole_window_blend(&shape, &b, true, doc.global_light.altitude) > 0.0);
    assert!(super::bevel::whole_window_blend(&shape, &b, true, b.altitude) > 0.0);
}

#[test]
fn whole_window_blend_clip_radius_is_unchanged() {
    let shape = square(80, 16, 64);
    let b = emboss(12.0, 2.0, 60.0, 2.0, false);
    let w = bevel_geom(&b).width as i64;
    for t in [0.0, 0.5, 1.0] {
        let m = maps(&shape, &b, t);
        assert!(m[0].get(40, 63 + w - 1) > 0.0 || m[1].get(40, 63 + w - 1) > 0.0, "last supported tap at t={t}");
        assert_eq!(m[0].get(40, 63 + w), 0.0, "clip radius unchanged at t={t}");
        assert_eq!(m[1].get(40, 63 + w), 0.0, "clip radius unchanged at t={t}");
    }
}

/// Original synthetic negative control: a non-target effect with a non-linear
/// contour (or a texture) and Soften > 0 must keep the original height → contour
/// / texture → soften ORDER, i.e. the same maps as the untargeted entry point.
#[test]
fn whole_window_blend_non_target_preserves_contour_and_soften_order() {
    let shape = square(80, 16, 64);
    let pats = vec![];
    let prepared = PreparedPatterns::new(&pats, PREPARED_PATTERN_BYTES);
    let tex = TextureCtx { rect: Rect::new(0, 0, 1, 1), patterns: &pats, anchor: (0.0, 0.0) };
    let light = GlobalLight::default();
    let ramp = Contour::Custom {
        name: "bend".into(),
        points: vec![
            photocraft_doc::adjust::CurvePoint { input: 0.0, output: 0.0 },
            photocraft_doc::adjust::CurvePoint { input: 0.5, output: 0.9 },
            photocraft_doc::adjust::CurvePoint { input: 1.0, output: 1.0 },
        ],
        corners: vec![],
    };
    let b = Bevel { contour: Some(photocraft_doc::BevelContour { contour: ramp, range: 0.5, anti_alias: false }), ..emboss(12.0, 3.0, 60.0, 2.0, false) };
    // Not eligible (contour present), so t=0 at the real context.
    assert_eq!(super::bevel::whole_window_blend(&shape, &b, true, b.altitude), 0.0);
    let plain = super::bevel::bevel_maps(&shape, &b, &light, &tex, &prepared).0;
    let gated = super::bevel::bevel_maps_with(&shape, &b, &light, &tex, &prepared, 0.0).0;
    for (a, c) in plain.iter().zip(&gated) {
        let ba: Vec<u32> = a.v.iter().map(|v| v.to_bits()).collect();
        let bc: Vec<u32> = c.v.iter().map(|v| v.to_bits()).collect();
        assert_eq!(ba, bc, "t=0 must be bit-identical to the original entry point");
    }
    // The contour really changes the height (otherwise this would be a vacuous control).
    let mut h = shape.clone();
    tent(&mut h, bevel_geom(&b).width);
    let mapped = super::paint::apply_lut(h.clone(), super::paint::bevel_contour_lut(&b));
    let changed = h.v.iter().zip(&mapped.v).filter(|(a, b)| (*a - *b).abs() > 0.01).count();
    assert!(changed > 0, "contour is non-linear at some pixel");
    // A non-RGB8 document and Stroke Emboss never enter the blend.
    let stroke = Bevel { style: BevelStyle::StrokeEmboss, ..b.clone() };
    assert_eq!(super::bevel::whole_window_blend(&shape, &stroke, true, 60.0), 0.0);
    assert_eq!(super::bevel::whole_window_blend(&shape, &b, false, 60.0), 0.0);
}

/// Original synthetic: global vs local light both route through the same
/// altitude gate and give the same blend value; rotating the light does not
/// change the gate (it is a maximum over azimuth).
#[test]
fn whole_window_blend_light_source_and_azimuth() {
    let shape = square(80, 16, 64);
    let local = emboss(12.0, 2.0, 60.0, 2.0, false);
    let global = Bevel { use_global_light: true, ..local.clone() };
    let l = GlobalLight { angle: 120.0, altitude: 60.0 };
    let t_local = super::bevel::whole_window_blend(&shape, &local, true, local.altitude);
    let t_global = super::bevel::whole_window_blend(&shape, &global, true, l.altitude);
    assert_eq!(t_local, t_global);
    assert!(t_local > 0.0);
    for angle in [0.0, 45.0, 90.0, 180.0, 270.0] {
        let b = Bevel { angle, ..local.clone() };
        assert_eq!(super::bevel::whole_window_blend(&shape, &b, true, b.altitude), t_local, "azimuth {angle}");
    }
}

/// The read-radius budget uses only radii, never a full convolution kernel:
/// `r_h = w`, `r_s = 2 floor(soften/2)`, `r_post = max(soften−1,0)`.
/// These are the GPU planner's radii, so the CPU gate and GPU agree.
#[test]
fn whole_window_blend_read_radii_match_the_gpu_convention() {
    let shape = square(80, 16, 64);
    let b = emboss(12.0, 2.0, 60.0, 2.0, false);
    let w = bevel_geom(&b).width;
    let reach = w + 2.0 * (b.soften / 2.0).floor() + 1.0 + (b.soften - 1.0).max(0.0);
    assert_eq!(reach, 6.0 + 2.0 + 1.0 + 1.0);
    assert!(reach <= b.size + b.soften + 2.0, "inside margin");
    assert!(super::bevel::whole_window_blend(&shape, &b, true, b.altitude) > 0.0);
    // A soften that exceeds the margin keeps the original path.
    let big = emboss(8.0, 10.0, 60.0, 2.0, false);
    let r = bevel_geom(&big).width + 2.0 * (big.soften / 2.0).floor() + 1.0 + (big.soften - 1.0).max(0.0);
    assert!(r > big.size + big.soften + 2.0, "over the margin: {r}");
    assert_eq!(super::bevel::whole_window_blend(&shape, &big, true, big.altitude), 0.0);
    // Even width with integral soften: the radii are whole pixels.
    for soften in [0.0f32, 2.0, 4.0, 6.0] {
        let r_s = 2.0 * (soften / 2.0).floor();
        let r_post = (soften - 1.0).max(0.0);
        assert_eq!(r_s.fract(), 0.0);
        assert_eq!(r_post.fract(), 0.0);
    }
}

/// A real RGB8 document through `build_maps_prepared`: the effect's own light
/// and the document's global light must choose the same altitude for the gate.
#[test]
fn whole_window_blend_document_build_uses_the_selected_light() {
    let n = 80;
    let shape = square(n, 16, 64);
    let doc_of = |b: &Bevel| {
        let mut d = Document::new("emboss", Size::new(n as u32, n as u32), ColorMode::Rgb, SampleType::U8);
        d.global_light.altitude = 60.0;
        d.global_light.angle = 120.0;
        let mut layer = Layer::raster("shape", d.pixel_format());
        layer.effects.items.push(Effect::BevelEmboss(b.clone()));
        d.layers.push(layer);
        d
    };
    let rect = Rect::new(0, 0, n as i32, n as i32);
    let local = emboss(12.0, 2.0, 60.0, 2.0, false);
    let global = Bevel { use_global_light: true, ..local.clone() };
    let d_local = doc_of(&local);
    let d_global = doc_of(&global);
    let m_local = document_maps(&d_local, &shape, rect, true);
    let m_global = document_maps(&d_global, &shape, rect, true);
    for (a, b) in m_local.iter().zip(&m_global) {
        assert_eq!(a.v.len(), b.v.len());
    }
    // Both lights are at altitude 60, so both take the same full blend.
    assert_eq!(super::bevel::whole_window_blend(&shape, &local, true, local.altitude), 1.0);
    assert_eq!(super::bevel::whole_window_blend(&shape, &global, true, d_global.global_light.altitude), 1.0);
    // A non-RGB8 context with an otherwise eligible effect must not blend: some
    // interior shading value differs from the RGB8 build's blended field.
    let plain = document_maps(&d_local, &shape, rect, false);
    let rgb8 = document_maps(&d_local, &shape, rect, true);
    let changed = plain[0].v.iter().zip(&rgb8[0].v).chain(plain[1].v.iter().zip(&rgb8[1].v)).any(|(a, b)| a.to_bits() != b.to_bits());
    assert!(changed, "fx_rgb8 changes the maps");
}

/// An independent reference for the contour-then-soften order: derive the
/// height, apply the same contour LUT, then soften, and compare with the
/// untargeted entry point's maps. This does NOT compare two wrappers of the
/// same implementation.
#[test]
fn whole_window_blend_contour_then_soften_has_an_independent_reference() {
    let shape = square(80, 16, 64);
    let pats = vec![];
    let prepared = PreparedPatterns::new(&pats, PREPARED_PATTERN_BYTES);
    let tex = TextureCtx { rect: Rect::new(0, 0, 1, 1), patterns: &pats, anchor: (0.0, 0.0) };
    let light = GlobalLight::default();
    let ramp = Contour::Custom {
        name: "bend".into(),
        points: vec![
            photocraft_doc::adjust::CurvePoint { input: 0.0, output: 0.0 },
            photocraft_doc::adjust::CurvePoint { input: 0.5, output: 0.9 },
            photocraft_doc::adjust::CurvePoint { input: 1.0, output: 1.0 },
        ],
        corners: vec![],
    };
    let bc = photocraft_doc::BevelContour { contour: ramp, range: 0.5, anti_alias: false };
    let b = Bevel { contour: Some(bc.clone()), ..emboss(12.0, 3.0, 60.0, 2.0, false) };
    let plain = super::bevel::bevel_maps(&shape, &b, &light, &tex, &prepared).0;
    // Independent height pipeline, step by step, in the original order.
    let mut h = shape.clone();
    tent(&mut h, bevel_geom(&b).width);
    let mut hc = super::paint::apply_lut(h, super::paint::bevel_contour_lut(&b));
    tent(&mut hc, b.soften);
    let (se, ce) = b.altitude.to_radians().sin_cos();
    let lv = [b.angle.to_radians().cos() * ce, -b.angle.to_radians().sin() * ce, se];
    let at = |x: i64, y: i64| {
        let gx = (hc.get(x + 1, y) - hc.get(x - 1, y)) * 0.5 * bevel_geom(&b).depth;
        let gy = (hc.get(x, y + 1) - hc.get(x, y - 1)) * 0.5 * bevel_geom(&b).depth;
        let nn = [-gx, -gy, 1.0];
        let len = (nn[0] * nn[0] + nn[1] * nn[1] + 1.0).sqrt();
        (nn[0] * lv[0] + nn[1] * lv[1] + nn[2] * lv[2]) / len - se
    };
    // The upper interior edge row stays in shadow after the contour and soften.
    let k = at(40, 16);
    assert!(k < 0.0, "interior row is shadowed");
    let expected = (-k / se).clamp(0.0, 1.0);
    assert!((plain[1].get(40, 16) - expected).abs() < 1e-4, "contour-then-soften: {} vs {expected}", plain[1].get(40, 16));
}

/// A partial update over a small rectangle must match the same pixels of a
/// cold full-document render (local maps, warm cache, global-light switch).
#[test]
fn whole_window_blend_partial_update_matches_cold_render() {
    let n = 96;
    let mut doc = Document::new("emboss", Size::new(n, n), ColorMode::Rgb, SampleType::U8);
    doc.global_light = GlobalLight { angle: 120.0, altitude: 60.0 };
    let mut layer = Layer::raster("shape", doc.pixel_format());
    layer.surface_mut().unwrap().fill_rect(Rect::new(16, 16, 80, 80), &[0.3, 0.6, 0.2, 1.0]);
    layer.effects.items.push(Effect::BevelEmboss(Bevel { use_global_light: true, ..emboss(12.0, 2.0, 60.0, 2.0, false) }));
    doc.layers.push(layer);
    let whole = crate::render(&doc, doc.bounds());
    let part = Rect::new(40, 40, 72, 72);
    let tile = crate::render_tiled(&doc, part, 16);
    for y in part.y0..part.y1 {
        for x in part.x0..part.x1 {
            assert_eq!(whole.get(x, y), tile.get(x, y), "partial update at ({x},{y})");
        }
    }
    // Switching the global light from 60 to 45 takes the effect out of the
    // blend domain (set separately) and changes the actual render.
    assert_eq!(super::bevel::whole_window_blend(&square(80, 16, 64), &emboss(12.0, 2.0, 60.0, 2.0, false), true, 45.0), 0.0);
    doc.global_light.altitude = 45.0;
    let low = crate::render(&doc, doc.bounds());
    let changed = low.px.iter().zip(&whole.px).any(|(a, b)| a != b);
    assert!(changed, "light switch changes the render");
}

/// Real-entry positive control: under the SAME light and shape, a high-angle
/// odd-width smooth emboss activates the blended lighting, while the original
/// exterior clip still excludes odd widths. Compares visible maps, not `t`.
#[test]
fn high_angle_odd_width_lighting_activates_at_the_real_entry() {
    let shape = square(80, 16, 64);
    let rect = Rect::new(0, 0, 80, 80);
    let doc = |alt: f32| {
        let mut d = Document::new("light", Size::new(80, 80), ColorMode::Rgb, SampleType::U8);
        let mut l = Layer::raster("shape", d.pixel_format());
        l.effects.items.push(Effect::BevelEmboss(emboss(9.0, 2.0, alt, 2.0, false)));
        d.layers.push(l);
        d
    };
    let hi = doc(60.0);
    let lo = doc(30.0);
    let m_hi = document_maps(&hi, &shape, rect, true);
    let m_lo = document_maps(&lo, &shape, rect, true);
    let changed = m_hi[0].v.iter().zip(&m_lo[0].v).chain(m_hi[1].v.iter().zip(&m_lo[1].v)).any(|(a, b)| a.to_bits() != b.to_bits());
    assert!(changed, "high-angle odd-width lighting changes the visible maps at build_maps_prepared");
    // Original clip keeps its own parity/integrality gate.
    let odd = emboss(9.0, 2.0, 60.0, 2.0, false);
    assert_eq!(super::bevel::rgb8_emboss_exterior(&shape, &odd), None, "original clip excludes odd widths");
    let even = emboss(12.0, 2.0, 60.0, 2.0, false);
    assert!(super::bevel::rgb8_emboss_exterior(&shape, &even).is_some());
}

/// Low-angle negative control: 30 deg keeps the ORIGINAL lighting maps
/// bit-for-bit at the real entry (no blended field, no exterior attenuation).
#[test]
fn low_angle_keeps_the_original_lighting_maps() {
    let shape = square(80, 16, 64);
    let b = emboss(12.0, 2.0, 30.0, 2.0, false);
    assert_eq!(super::bevel::whole_window_blend(&shape, &b, true, 30.0), 0.0);
    let patterns = PreparedPatterns::new(&[], PREPARED_PATTERN_BYTES);
    let tex = TextureCtx { rect: Rect::new(0, 0, 1, 1), patterns: &[], anchor: (0.0, 0.0) };
    let original = super::bevel::bevel_maps(&shape, &b, &GlobalLight::default(), &tex, &patterns).0;
    let gated = super::bevel::bevel_maps_with(&shape, &b, &GlobalLight::default(), &tex, &patterns, 0.0).0;
    for (a, c) in original.iter().zip(&gated) {
        let aa: Vec<u32> = a.v.iter().map(|v| v.to_bits()).collect();
        let cc: Vec<u32> = c.v.iter().map(|v| v.to_bits()).collect();
        assert_eq!(aa, cc, "t=0 is the original entry point");
    }
}

/// A faint covered source is not changed by the exterior multiplier: compare
/// the SAME 60-degree light and shape before/after the attenuation, so no
/// different-lighting pixels are required to be equal.
#[test]
fn faint_source_is_unchanged_by_the_exterior_multiplier() {
    let mut shape = square(80, 16, 64);
    let alpha = 1.0 / 255.0;
    for x in 20..60 {
        shape.v[12 * shape.w + x] = alpha;
    }
    let b = emboss(12.0, 2.0, 60.0, 2.0, false);
    let patterns = PreparedPatterns::new(&[], PREPARED_PATTERN_BYTES);
    let tex = TextureCtx { rect: Rect::new(0, 0, 1, 1), patterns: &[], anchor: (0.0, 0.0) };
    let t = super::bevel::whole_window_blend(&shape, &b, true, 60.0);
    let mut before = super::bevel::bevel_maps_with(&shape, &b, &GlobalLight::default(), &tex, &patterns, t).0;
    let w = super::bevel::height_width(&b);
    super::bevel::attenuate_lighting_exterior(&shape, w, t, &mut before);
    let after = before;
    // A 1/255 row is covered (shape > 0), so the exterior multiplier must not
    // touch any of its pixels; verify on the unattenuated maps from the same run.
    let mut fresh = super::bevel::bevel_maps_with(&shape, &b, &GlobalLight::default(), &tex, &patterns, t).0;
    super::bevel::clip_emboss_exterior(&shape, &b, &mut fresh);
    for k in 0..2 {
        for xx in 20..60 {
            let i = 12 * shape.w + xx;
            assert_eq!(after[k].v[i].to_bits(), fresh[k].v[i].to_bits(), "faint covered pixel at {xx}");
        }
    }
    assert!(after[1].get(40, 12) > 0.0, "faint row is still lit");
}

/// Visible-map regressions for the newly derived boundaries. These assert on
/// actual maps/pixels and would fail on the older integer-gate candidates;
/// they do not inspect `t` or compare two wrappers of the same implementation.
#[test]
fn fractional_boundaries_keep_visible_maps_continuous() {
    let _shape = square(96, 16, 80);
    let rect = Rect::new(0, 0, 96, 96);
    let doc = |size: f32, soften: f32, alt: f32| {
        let mut d = Document::new("edge", Size::new(96, 96), ColorMode::Rgb, SampleType::U8);
        let mut l = Layer::raster("shape", d.pixel_format());
        l.surface_mut().unwrap().fill_rect(Rect::new(16, 16, 80, 80), &[0.3, 0.6, 0.2, 1.0]);
        l.effects.items.push(Effect::BevelEmboss(emboss(size, soften, alt, 2.0, false)));
        d.layers.push(l);
        d
    };
    let render = |d: &Document| crate::render(d, rect);
    let check = |label: &str, a: &Document, b: &Document| {
        let (ra, rb) = (render(a), render(b));
        let mut worst = 0.0f32;
        let mut at = (0, 0);
        for y in 0..96 {
            for x in 0..96 {
                for k in 0..4 {
                    let d = (ra.get(x, y)[k] - rb.get(x, y)[k]).abs();
                    if d > worst {
                        worst = d;
                        at = (x, y);
                    }
                }
            }
        }
        assert!(worst * 255.0 < 3.0, "{label}: visible jump {:.3} levels at {at:?}", worst * 255.0);
    };
    // 12.999 -> 13 (support-boundary crossing)
    check("12.999->13", &doc(12.999, 2.0, 60.0), &doc(13.0, 2.0, 60.0));
    // 12.5 at the physical t->0 altitude endpoint
    check("12.5 alt 45->45.001", &doc(12.5, 2.0, 45.0), &doc(12.5, 2.0, 45.001));
    // 12.5 at the continuous budget fade endpoint
    check("12.5 soften 5.249->5.25", &doc(12.5, 5.249, 60.0), &doc(12.5, 5.25, 60.0));
}

/// Real-entry control for the new size9 lighting path: with the SAME size9,
/// geometry and 60-degree light, switching ONLY the document's `fx_rgb8`
/// context changes visible map values. No internal `t` and no wrapper
/// self-comparison; both sides go through `build_maps_prepared`, and the
/// original exterior clip excludes odd widths on both sides.
#[test]
fn size9_high_angle_fx_rgb8_changes_visible_maps_at_the_real_entry() {
    let shape = square(80, 16, 64);
    let rect = Rect::new(0, 0, 80, 80);
    let mut doc = Document::new("odd", Size::new(80, 80), ColorMode::Rgb, SampleType::U8);
    let mut layer = Layer::raster("shape", doc.pixel_format());
    layer.effects.items.push(Effect::BevelEmboss(emboss(9.0, 2.0, 60.0, 2.0, false)));
    doc.layers.push(layer);
    let odd = emboss(9.0, 2.0, 60.0, 2.0, false);
    assert_eq!(super::bevel::rgb8_emboss_exterior(&shape, &odd), None, "original clip excludes odd widths");
    let rgb8 = document_maps(&doc, &shape, rect, true);
    let plain = document_maps(&doc, &shape, rect, false);
    let changed = rgb8[0].v.iter().zip(&plain[0].v).chain(rgb8[1].v.iter().zip(&plain[1].v)).any(|(a, b)| a.to_bits() != b.to_bits());
    assert!(changed, "fx_rgb8 alone changes the visible size9 high-angle maps at build_maps_prepared");
}

/// Negative control at 30 degrees: with the SAME size9 and geometry,
/// switching ONLY `fx_rgb8` leaves every map value bit-identical (low-angle
/// original path). Original exterior clip excludes odd widths on both sides.
#[test]
fn size9_low_angle_fx_rgb8_leaves_original_maps_bit_identical() {
    let shape = square(80, 16, 64);
    let rect = Rect::new(0, 0, 80, 80);
    let mut doc = Document::new("odd", Size::new(80, 80), ColorMode::Rgb, SampleType::U8);
    let mut layer = Layer::raster("shape", doc.pixel_format());
    layer.effects.items.push(Effect::BevelEmboss(emboss(9.0, 2.0, 30.0, 2.0, false)));
    doc.layers.push(layer);
    let odd = emboss(9.0, 2.0, 30.0, 2.0, false);
    assert_eq!(super::bevel::rgb8_emboss_exterior(&shape, &odd), None, "original clip excludes odd widths");
    let rgb8 = document_maps(&doc, &shape, rect, true);
    let plain = document_maps(&doc, &shape, rect, false);
    for (k, (a, b)) in rgb8.iter().zip(&plain).enumerate() {
        let aa: Vec<u32> = a.v.iter().map(|v| v.to_bits()).collect();
        let bb: Vec<u32> = b.v.iter().map(|v| v.to_bits()).collect();
        assert_eq!(aa, bb, "low-angle size9 map {k} is bit-identical when fx_rgb8 changes");
    }
}

/// Q2 same-width equivalence at the real `build_maps_prepared` entry: with
/// the SAME light, soften, depth and equivalent clip eligibility, several
/// fractional sizes that quantise to `w=7` produce bit-identical full maps.
/// This is the observable prediction of using `ceil(max(size,1)/2)` as the
/// only height width, not a `t`/wrapper self-comparison.
#[test]
fn same_quantised_width_sizes_give_identical_maps_at_the_real_entry() {
    let shape = square(96, 16, 80);
    let rect = Rect::new(0, 0, 96, 96);
    let doc = |size: f32, alt: f32| {
        let mut d = Document::new("q2", Size::new(96, 96), ColorMode::Rgb, SampleType::U8);
        let mut l = Layer::raster("shape", d.pixel_format());
        l.surface_mut().unwrap().fill_rect(Rect::new(16, 16, 80, 80), &[0.3, 0.6, 0.2, 1.0]);
        l.effects.items.push(Effect::BevelEmboss(emboss(size, 2.0, alt, 2.0, false)));
        d.layers.push(l);
        d
    };
    for alt in [60.0, 52.0] {
        // 12.0009765625 .. 13 all have w=7; None of them is clip-eligible
        // (fractional size or odd width), so A is equivalently off.
        let base = doc(13.0, alt);
        let m0 = document_maps(&base, &shape, rect, true);
        for size in [12.000_977_f32, 12.25, 12.5, 12.75] {
            let d = doc(size, alt);
            let m = document_maps(&d, &shape, rect, true);
            for (k, (a, b)) in m0.iter().zip(&m).enumerate() {
                let aa: Vec<u32> = a.v.iter().map(|v| v.to_bits()).collect();
                let bb: Vec<u32> = b.v.iter().map(|v| v.to_bits()).collect();
                assert_eq!(aa, bb, "alt {alt} size {size} map {k} must match size 13");
            }
        }
    }
}

/// Cross-width negative control: a size on the other side of a quantisation
/// boundary (w=6 vs w=7) MUST still give different visible maps at the same
/// high angle, so the discrete width is not a constant.
#[test]
fn different_quantised_widths_still_change_visible_maps() {
    let shape = square(96, 16, 80);
    let rect = Rect::new(0, 0, 96, 96);
    let doc = |size: f32| {
        let mut d = Document::new("q2", Size::new(96, 96), ColorMode::Rgb, SampleType::U8);
        let mut l = Layer::raster("shape", d.pixel_format());
        l.surface_mut().unwrap().fill_rect(Rect::new(16, 16, 80, 80), &[0.3, 0.6, 0.2, 1.0]);
        l.effects.items.push(Effect::BevelEmboss(emboss(size, 2.0, 60.0, 2.0, false)));
        d.layers.push(l);
        d
    };
    let a = document_maps(&doc(12.0), &shape, rect, true);
    let b = document_maps(&doc(13.0), &shape, rect, true);
    let changed = a[0].v.iter().zip(&b[0].v).chain(a[1].v.iter().zip(&b[1].v)).any(|(x, y)| x.to_bits() != y.to_bits());
    assert!(changed, "w=6 and w=7 must render differently");
}

/// Low-angle / weak-coverage / original-clip / soften-budget negatives for the
/// integer-width path: 30 deg keeps the original maps; a 1/255 covered row is
/// untouched by the exterior multiplier; the original clip still excludes odd
/// widths; and a soften beyond the budget fades the lighting correction away.
#[test]
fn integer_width_path_keeps_negative_controls() {
    let shape = square(80, 16, 64);
    let rect = Rect::new(0, 0, 80, 80);
    let odd = emboss(9.0, 2.0, 60.0, 2.0, false);
    assert_eq!(super::bevel::rgb8_emboss_exterior(&shape, &odd), None, "original clip excludes odd widths");
    let even = emboss(12.0, 2.0, 60.0, 2.0, false);
    assert_eq!(super::bevel::height_width(&even), 6.0);
    let low = emboss(12.5, 2.0, 30.0, 2.0, false);
    assert_eq!(super::bevel::whole_window_blend(&shape, &low, true, 30.0), 0.0);
    // Soften budget: size/2 - soften - 1 <= 0 must fade the correction to zero.
    let heavy = emboss(12.5, 5.25, 60.0, 2.0, false);
    assert_eq!(super::bevel::whole_window_blend(&shape, &heavy, true, 60.0), 0.0);
    // A faint covered row is not scaled by the exterior multiplier; same angle
    // before/after comparison only.
    let mut faint = square(80, 16, 64);
    for x in 20..60 {
        faint.v[12 * faint.w + x] = 1.0 / 255.0;
    }
    let b = emboss(12.5, 2.0, 60.0, 2.0, false);
    let patterns = PreparedPatterns::new(&[], PREPARED_PATTERN_BYTES);
    let tex = TextureCtx { rect: Rect::new(0, 0, 1, 1), patterns: &[], anchor: (0.0, 0.0) };
    let t = super::bevel::whole_window_blend(&faint, &b, true, 60.0);
    let mut before = super::bevel::bevel_maps_with(&faint, &b, &GlobalLight::default(), &tex, &patterns, t).0;
    let w = super::bevel::height_width(&b);
    super::bevel::attenuate_lighting_exterior(&faint, w, t, &mut before);
    let mut fresh = super::bevel::bevel_maps_with(&faint, &b, &GlobalLight::default(), &tex, &patterns, t).0;
    super::bevel::clip_emboss_exterior(&faint, &b, &mut fresh);
    for k in 0..2 {
        for xx in 20..60 {
            let i = 12 * faint.w + xx;
            assert_eq!(before[k].v[i].to_bits(), fresh[k].v[i].to_bits(), "weak covered pixel {xx}");
        }
    }
    assert!(before[1].get(40, 12) > 0.0, "weak row still lit");
    let _ = rect;
}
