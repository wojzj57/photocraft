//! Outer Softer glow's Spread in RGB8 and on the shared fractional path.
//!
//! The 24% and 25% measurements are for RGB8 solid glows. Only the byte mask uses
//! Size minus the rounded radius. The depth-free map retains the fractional width.

use super::paint::outer_glow_map;
use super::*;

const DOC_W: usize = 96;
const DOC_H: usize = 96;

/// A solid rectangle x 32..64, y 32..64 on the 96 × 96 map.
fn document_shape() -> Map {
    let mut m = Map::new(DOC_W, DOC_H, 0.0);
    for y in 32..64 {
        for x in 32..64 {
            m.v[y * DOC_W + x] = 1.0;
        }
    }
    m
}

/// The glow-02 settings on the synthetic shape: Softer, Linear, Range 75 %.
fn glow(size: f32, spread: f32) -> Glow {
    Glow {
        common: photocraft_doc::FxCommon::new(BlendMode::Normal, 1.0),
        paint: FxPaint::Color(photocraft_color::Color::BLACK),
        technique: GlowTechnique::Softer,
        spread,
        size,
        contour: Contour::Linear,
        anti_alias: false,
        range: 0.75,
        jitter: 0.0,
        noise: 0.0,
        source: GlowSource::Edge,
    }
}

/// The map `glow_map` builds for an outer Softer glow from an explicit `(radius, blur width)`
/// split: dilate, blur, then the glow's Range transfer.
fn map_with_split(shape: &Map, g: &Glow, (r, bw): (f32, f32)) -> Map {
    let mut m = dilate(shape, r);
    blur(&mut m, bw);
    super::paint::apply_lut(m, glow_paint_lut(g, false))
}

/// The shared split: rounded radius `size × spread`, width `size × (1 − spread)`.
fn shared_split(size: f32, spread: f32) -> (f32, f32) {
    ((size * spread).round(), size * (1.0 - spread))
}

/// A hash over every coverage value of a map: the map is bit-for-bit unchanged iff this is.
fn bit_hash(m: &Map) -> u64 {
    let mut h: u64 = 0xcbf2_9ce4_8422_2325;
    for v in &m.v {
        h = (h ^ u64::from(v.to_bits())).wrapping_mul(0x0000_0100_0000_01b3);
    }
    h
}

/// At 25% the 13.5 px fractional tent reaches two rows beyond the RGB8 byte mask.
#[test]
fn only_the_rgb8_spread_mask_shortens_the_odd_width_tail() {
    let shape = document_shape();
    let g = glow(18.0, 0.25);
    let got = outer_glow_map(&shape, &g, (0, 0), true);
    let (r, _) = shared_split(18.0, 0.25);
    assert_eq!(r, 5.0, "round(18 × 0.25) = 5");
    let old = outer_glow_map(&shape, &g, (0, 0), false);
    assert_eq!(bit_hash(&old), bit_hash(&map_with_split(&shape, &g, shared_split(18.0, 0.25))));
    assert_ne!(bit_hash(&got), bit_hash(&old), "widths 13 and 13.5 must give different maps");
    // A 13 px tent has radius 12, a 13.5 px tent radius 14: rows 13 and 14 are the old tail.
    assert!(old.get(48, 13) > 0.0, "the old 13.5 px tent reaches row 13");
    assert_eq!(got.get(48, 13), 0.0, "the 13 px tent stops before row 13");
    assert_eq!(got.get(48, 14), 0.0, "the 13 px tent stops before row 14");
    assert!(got.get(48, 15) > 0.0, "the 13 px tent still reaches row 15");
    // The bottom edge mirrors the top: the dilated shape ends at row 68, the 13 px tent reaches
    // row 80, and the old 13.5 px tent reaches row 82.
    assert!(got.get(48, 80) > 0.0, "the 13 px tent reaches row 80");
    assert_eq!(got.get(48, 81), 0.0, "the 13 px tent stops before row 81");
    assert!(old.get(48, 82) > 0.0, "the old 13.5 px tent reaches row 82");
    assert_eq!(old.get(48, 83), 0.0, "the old 13.5 px tent stops before row 83");
}

/// At 24% the fractional and rounded centred tents have the same reach but different taps.
#[test]
fn round_down_spread_keeps_fractional_taps_outside_the_byte_path() {
    let shape = document_shape();
    let g = glow(18.0, 0.24);
    let (r, _) = shared_split(18.0, 0.24);
    assert_eq!(r, 4.0, "round(18 × 0.24) = 4");
    let want = map_with_split(&shape, &g, shared_split(18.0, 0.24));
    assert_ne!(bit_hash(&want), bit_hash(&map_with_split(&shape, &g, (4.0, 14.0))));
    let aa = Glow { anti_alias: true, ..g.clone() };
    let gradient = Glow { paint: FxPaint::Gradient(Gradient::default()), ..g.clone() };
    for (g, rgb8) in [(g, false), (aa, true), (gradient, true)] {
        let got = outer_glow_map(&shape, &g, (0, 0), rgb8);
        assert_eq!(bit_hash(&got), bit_hash(&want));
    }
}

/// Oversize glows retain the shared fractional blur and its width clamp.
#[test]
fn width_bounds_keep_the_blur_clamp() {
    let shape = document_shape();
    let g = glow(1001.0, 0.25);
    let share = shared_split(1001.0, 0.25);
    assert_eq!(share.0, 250.0);
    assert!(1001.0 - share.0 > 1.0 && share.1 > 1.0);
    let clamped = map_with_split(&shape, &g, (250.0, MAX_REACH));
    assert_eq!(bit_hash(&outer_glow_map(&shape, &g, (0, 0), true)), bit_hash(&clamped), "the blur clamps to MAX_REACH");
    assert_eq!(bit_hash(&map_with_split(&shape, &g, share)), bit_hash(&clamped), "the shared 750.75 px width clamps to the same tent");
}

/// Whole products retain the shared split, including the even-width spread test
/// `outer_glow_range_one_with_spread_keeps_todays_profile`
/// (Size 10, Spread 20 % → radius 2, width 8) and the other integer products.
#[test]
fn integer_product_spread_keeps_the_shared_split() {
    let shape = document_shape();
    for (size, spread) in [(10.0, 0.2), (4.0, 0.25), (18.0, 0.5), (20.0, 0.25), (10.0, 0.5)] {
        let g = glow(size, spread);
        let share = shared_split(size, spread);
        assert_eq!(share.1, size - share.0, "Size {size} × Spread {spread} is a whole radius");
        let got = outer_glow_map(&shape, &g, (0, 0), true);
        let want = map_with_split(&shape, &g, share);
        assert_eq!(bit_hash(&got), bit_hash(&want), "Size {size} Spread {spread} moved off the shared split");
    }
}

/// Spread 0 stays on the shared split at every Size.
#[test]
fn zero_spread_keeps_the_shared_split() {
    let shape = document_shape();
    for size in [0.0, 2.0, 3.0, 10.0, 18.0] {
        let g = glow(size, 0.0);
        let got = outer_glow_map(&shape, &g, (0, 0), true);
        let want = map_with_split(&shape, &g, shared_split(size, 0.0));
        assert_eq!(bit_hash(&got), bit_hash(&want), "Size {size} Spread 0 moved");
    }
}

/// The Size 1 taps of Spread 0 and every Size 1 Spread stay exactly as they were.
#[test]
fn size_one_keeps_its_taps_and_the_shared_split() {
    let shape = document_shape();
    let one = glow(1.0, 0.0);
    let mut m = shape.clone();
    super::blur::size_one_blur(&mut m);
    let want = super::paint::apply_lut(m, glow_paint_lut(&one, false));
    assert_eq!(bit_hash(&outer_glow_map(&shape, &one, (0, 0), true)), bit_hash(&want), "Size 1 Spread 0 left the size-one taps");
    for spread in [0.25, 0.5, 1.0] {
        let g = glow(1.0, spread);
        let got = outer_glow_map(&shape, &g, (0, 0), true);
        let want = map_with_split(&shape, &g, shared_split(1.0, spread));
        assert_eq!(bit_hash(&got), bit_hash(&want), "Size 1 Spread {spread} moved off the shared split");
    }
}

/// A fractional Size keeps the shared split even where the rounded radius is at least 1 and the
/// deducted width would be above 1.
#[test]
fn fractional_size_keeps_the_shared_split() {
    let shape = document_shape();
    for (size, spread) in [(18.5, 0.25), (10.5, 0.2), (3.5, 0.5), (2.5, 0.5)] {
        let g = glow(size, spread);
        let share = shared_split(size, spread);
        assert!(share.0 >= 1.0 && size - share.0 > 1.0 && share.1 != size - share.0, "Size {size} Spread {spread} must discriminate the fractional gate");
        let got = outer_glow_map(&shape, &g, (0, 0), true);
        let want = map_with_split(&shape, &g, share);
        assert_eq!(bit_hash(&got), bit_hash(&want), "Size {size} Spread {spread} moved off the shared split");
    }
}

/// A rounded radius of 0 (Spread too small to dilate) stays on the shared split.
#[test]
fn rounded_radius_zero_keeps_the_shared_split() {
    let shape = document_shape();
    for (size, spread) in [(10.0, 0.04), (18.0, 0.02), (10.0, 0.02), (3.0, 0.1)] {
        let g = glow(size, spread);
        let share = shared_split(size, spread);
        assert_eq!(share.0, 0.0, "Size {size} Spread {spread} must round to radius 0");
        assert_ne!(share.1, size - share.0, "Size {size} Spread {spread} must discriminate the radius gate");
        let got = outer_glow_map(&shape, &g, (0, 0), true);
        let want = map_with_split(&shape, &g, share);
        assert_eq!(bit_hash(&got), bit_hash(&want), "Size {size} Spread {spread} moved off the shared split");
    }
}

/// A remaining width of 1 px or less is degenerate (the identity blur): keep the shared split,
/// including where its own width is a soft 1.2–1.5 px tent.
#[test]
fn degenerate_remaining_width_keeps_the_shared_split() {
    let shape = document_shape();
    for (size, spread) in [(3.0, 0.5), (10.0, 0.85), (10.0, 0.88), (18.0, 0.92), (10.0, 0.95), (2.0, 0.5), (18.0, 0.97)] {
        let g = glow(size, spread);
        let share = shared_split(size, spread);
        assert!(share.0 >= 1.0 && size - share.0 <= 1.0, "Size {size} Spread {spread}: r {} remaining {}", share.0, size - share.0);
        let got = outer_glow_map(&shape, &g, (0, 0), true);
        let want = map_with_split(&shape, &g, share);
        assert_eq!(bit_hash(&got), bit_hash(&want), "Size {size} Spread {spread} moved off the shared split");
    }
}

/// A custom contour keeps the shared split (its reach cap reads the same width).
#[test]
fn custom_contour_keeps_the_shared_split() {
    let shape = document_shape();
    let cone = Contour::Custom {
        name: "Cone".into(),
        points: [(0.0, 0.0), (0.5, 1.0), (1.0, 0.0)].iter().map(|&(input, output)| photocraft_doc::adjust::CurvePoint { input, output }).collect(),
        corners: vec![],
    };
    let g = Glow { contour: cone, ..glow(18.0, 0.25) };
    let share = shared_split(18.0, 0.25);
    let got = outer_glow_map(&shape, &g, (0, 0), true);
    let want = map_with_split(&shape, &g, share);
    assert_eq!(bit_hash(&got), bit_hash(&want), "the custom contour moved off the shared split");
    let deducted = map_with_split(&shape, &g, (5.0, 13.0));
    assert_ne!(bit_hash(&got), bit_hash(&deducted), "the custom contour must not take the deducted width");
}

/// The inner glow keeps the shared split.
#[test]
fn inner_glow_keeps_the_shared_split() {
    let shape = document_shape();
    let g = glow(18.0, 0.25);
    let share = shared_split(18.0, 0.25);
    let inner_map = |bw: f32| {
        let src = shape.clone().map(|a| 1.0 - a);
        let mut m = dilate(&src, share.0);
        blur(&mut m, bw);
        let mut m = super::paint::apply_lut(m, glow_paint_lut(&g, true));
        for (v, a) in m.v.iter_mut().zip(&shape.v) {
            *v *= a;
        }
        m
    };
    let got = glow_map(&shape, &g, true, (0, 0));
    assert_eq!(bit_hash(&got), bit_hash(&inner_map(share.1)), "the inner glow moved off the shared split");
    assert_ne!(bit_hash(&got), bit_hash(&inner_map(13.0)), "the inner glow must not take the deducted width");
}

/// Drop and inner shadows keep the shared split.
#[test]
fn shadows_keep_the_shared_split() {
    let shape = document_shape();
    let light = GlobalLight::default();
    let s = Shadow {
        common: photocraft_doc::FxCommon::new(BlendMode::Normal, 1.0),
        color: photocraft_color::Color::BLACK,
        angle: 120.0,
        use_global_light: false,
        distance: 7.0,
        spread: 0.25,
        size: 18.0,
        contour: Contour::Linear,
        anti_alias: false,
        noise: 0.0,
        knocks_out: true,
    };
    let share = shared_split(18.0, 0.25);
    let (dx, dy) = offset(120.0, 7.0);
    let want = |inner: bool| {
        let src = if inner { shape.clone().map(|a| 1.0 - a) } else { shape.clone() };
        let m = src.shifted(dx, dy, if inner { 1.0 } else { 0.0 });
        let mut m = dilate(&m, share.0);
        blur(&mut m, share.1);
        if inner {
            for (v, a) in m.v.iter_mut().zip(&shape.v) {
                *v *= a;
            }
        }
        m
    };
    assert_eq!(bit_hash(&shadow_map(&shape, &s, &light, false, (0, 0))), bit_hash(&want(false)), "the drop shadow moved off the shared split");
    assert_eq!(bit_hash(&shadow_map(&shape, &s, &light, true, (0, 0))), bit_hash(&want(true)), "the inner shadow moved off the shared split");
}

/// Special values and out-of-range Spreads stay on the shared split.
#[test]
fn special_values_keep_the_shared_split() {
    let shape = document_shape();
    let cases: [(f32, f32); 12] = [
        (f32::NAN, 0.25),
        (f32::INFINITY, 0.25),
        (f32::NEG_INFINITY, 0.25),
        (18.0, f32::NAN),
        (18.0, f32::INFINITY),
        (18.0, f32::NEG_INFINITY),
        (18.0, -0.25),
        (18.0, 1.0),
        (18.0, 1.25),
        (-18.0, 0.25),
        (0.0, 0.25),
        (1e38, 10.0),
    ];
    for (size, spread) in cases {
        let g = glow(size, spread);
        let share = shared_split(size, spread);
        let got = outer_glow_map(&shape, &g, (0, 0), true);
        let want = map_with_split(&shape, &g, share);
        assert_eq!(bit_hash(&got), bit_hash(&want), "Size {size} Spread {spread} moved off the shared split");
    }
}

/// At 60%, the product rounds exactly to six in f32 but 10 × (1 − 0.6) falls
/// just below four. Only the two neighbouring fractional products use whole boxes.
#[test]
fn rgb8_keeps_integral_spread_despite_subtraction_roundoff() {
    let shape = document_shape();
    let mask = |spread| bit_hash(&outer_glow_map(&shape, &glow(10.0, spread), (0, 0), true));
    let original = bit_hash(&map_with_split(&shape, &glow(10.0, 0.6), shared_split(10.0, 0.6)));
    assert_eq!(mask(0.6), original);
    assert_ne!(mask(0.59), original);
    assert_eq!(mask(0.59), mask(0.61));
}

/// The measured 24% straight edge at half opacity, reproduced on a synthetic square.
/// Reuse the layer across a depth change at the same location and after a translation.
#[test]
fn rgb8_even_spread_matches_the_measured_edge_across_depth_changes() {
    use photocraft_color::{ColorMode, SampleType};
    let mut doc = photocraft_doc::Document::new("edge", photocraft_geom::Size::new(96, 96), ColorMode::Rgb, SampleType::U8);
    let mut layer = Layer::raster("square", doc.pixel_format());
    layer.surface_mut().unwrap().fill_rect(Rect::new(32, 32, 64, 64), &[1.0; 4]);
    let mut g = glow(18.0, 0.24);
    g.common = photocraft_doc::FxCommon::new(BlendMode::Screen, 0.5);
    layer.effects.items.push(Effect::OuterGlow(g));
    let bounds = doc.bounds();
    let edge = |b: &Buffer| (1..=18).map(|d| (b.get(48, 32 - d)[3] * 255.0).round() as u8).collect::<Vec<_>>();
    let measured = [123, 113, 103, 91, 79, 68, 58, 48, 39, 32, 25, 18, 13, 9, 5, 3, 1, 0];
    let original = crate::render_layer_in(&doc, &layer, bounds);
    assert_eq!(edge(&original), measured);
    doc.depth = SampleType::U16;
    let high = crate::render_layer_in(&doc, &layer, bounds);
    assert_ne!(edge(&high), measured);
    assert_eq!(high.px, crate::render_layer(&layer, bounds).px);
    let s = layer.surface().unwrap();
    *layer.surface_mut().unwrap() = s.translated(1, 0, s.content_bounds());
    doc.depth = SampleType::U8;
    doc.layers.push(layer);
    assert_eq!(edge(&crate::render(&doc, bounds)), measured);
}

#[test]
fn spread_glow_group_and_child_follow_document_format_across_moves() {
    use photocraft_color::{ColorMode, SampleType};
    use photocraft_doc::Document;
    use photocraft_geom::{Size, TILE_SIZE};

    let _guard = crate::fx_cache::FX_TEST_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let rgb8 = (ColorMode::Rgb, SampleType::U8);
    for other in [(ColorMode::Rgb, SampleType::U16), (ColorMode::Rgb, SampleType::F32), (ColorMode::Grayscale, SampleType::U8)] {
        let mut doc = Document::new("glows", Size::new(2 * TILE_SIZE as u32 + 64, 64), rgb8.0, rgb8.1);
        let mut child = Layer::raster("square", doc.pixel_format());
        child.surface_mut().unwrap().fill_rect(Rect::new(16, 16, 48, 48), &[1.0; 4]);
        let pixels = child.surface().unwrap().clone();
        child.effects.items.push(Effect::OuterGlow(glow(7.0, 0.2)));
        let mut group = Layer::group("group", vec![child]);
        group.effects.items.push(Effect::OuterGlow(glow(7.0, 0.2)));
        doc.layers.push(group);

        // Whole-tile moves retain the pixel allocation. Only the cold reference
        // gets fresh IDs, including the child whose glow shapes the group's glow.
        let mut check = |format, dx| {
            (doc.mode, doc.depth) = format;
            let child = &mut doc.layers[0].children_mut().unwrap()[0];
            *child.surface_mut().unwrap() = pixels.translated(dx, 0, pixels.content_bounds());
            let rect = Rect::new(0, 0, 64, 64).translate(dx, 0);
            let group = &doc.layers[0];
            let child = &group.children().unwrap()[0];
            let full = crate::render(&doc, rect);
            let leaf = crate::render_layer_in(&doc, child, rect);
            for (layer, warm) in [(group, &full), (child, &leaf)] {
                let cold = crate::render_layer_in(&doc, &layer.duplicate(), rect);
                assert!(warm.px == cold.px, "{}: stale glow at {format:?}, dx {dx}", layer.name);
            }
            // The first probe is beyond the child's glow. The second sees the child alone.
            [full.get(dx + 32, 6)[3], leaf.get(dx + 32, 12)[3]]
        };
        let initial = check(rgb8, 0);
        let changed = check(other, 0);
        assert!(initial.iter().zip(changed).all(|(a, b)| *a != b), "{other:?}: {initial:?} vs {changed:?}");
        assert_eq!(check(rgb8, TILE_SIZE), initial);
        assert_eq!(check(other, 2 * TILE_SIZE), changed);
        assert_eq!(check(rgb8, 2 * TILE_SIZE), initial);
    }
}

/// The on-demand paths (whole, tiles, bands, and a smaller part) agree pixel for pixel on a
/// document carrying the glow-02 settings, over an opaque backdrop and over transparency.
#[test]
fn spread_outer_glow_renders_the_same_in_tiles_bands_and_parts() {
    use photocraft_color::{ColorMode, PixelFormat, SampleType};
    use photocraft_doc::Document;
    use photocraft_geom::Size;
    for background in [true, false] {
        let mut d = if background {
            Document::with_background("spread bands", Size::new(96, 96), ColorMode::Rgb, SampleType::U8, photocraft_color::Color::WHITE)
        } else {
            Document::new("spread bands", Size::new(96, 96), ColorMode::Rgb, SampleType::U8)
        };
        let mut l = Layer::raster("shape", PixelFormat::RGBA8);
        l.surface_mut().unwrap().fill_rect(Rect::new(32, 32, 64, 64), &[0.0, 0.4, 1.0, 1.0]);
        l.effects.items = vec![Effect::OuterGlow(glow(18.0, 0.25))];
        d.layers.push(l);
        let whole = crate::render(&d, d.bounds());
        let mut bands = Vec::new();
        crate::render_bands(&d, d.bounds(), 16, |b| -> Result<(), ()> {
            bands.push(b);
            Ok(())
        })
        .unwrap();
        assert!(!bands.is_empty(), "background {background}: no band rendered");
        for band in &bands {
            for y in band.rect.y0..band.rect.y1 {
                for x in band.rect.x0..band.rect.x1 {
                    assert_eq!(band.get(x, y), whole.get(x, y), "background {background}: band differs at ({x},{y})");
                }
            }
        }
        assert_eq!(crate::render_tiled(&d, d.bounds(), 16).px, whole.px, "background {background}: tiled render differs");
        // The glow reaches the straight top edge of the dilated shape: row 15 is lit, row 13 is
        // not (the same reach as the map test).
        let lit = if background { 1.0 - whole.get(48, 15)[0] } else { whole.get(48, 15)[3] };
        let unlit = if background { 1.0 - whole.get(48, 13)[0] } else { whole.get(48, 13)[3] };
        assert!(lit > 0.0, "background {background}: row 15 should be lit, got {lit}");
        assert_eq!(unlit, 0.0, "background {background}: row 13 should be clear, got {unlit}");
    }
}
