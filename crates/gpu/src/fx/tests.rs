use super::*;
use photocraft_color::BlendMode;
use photocraft_doc::{Bevel, FxCommon};

#[test]
fn rgb8_shadow_reuse_is_limited_to_ordinary_rasters() {
    use photocraft_color::{ColorMode, SampleType};
    use photocraft_doc::Document;
    use photocraft_geom::Size;

    let mut doc = Document::new("map reuse", Size::new(32, 32), ColorMode::Rgb, SampleType::U8);
    let mut layer = Layer::raster("pixels", doc.pixel_format());
    layer.surface_mut().unwrap().fill_rect(Rect::new(8, 8, 24, 24), &[1.0; 4]);
    let Effect::DropShadow(mut shadow) = Effect::default_drop_shadow() else { unreachable!() };
    shadow.size = 7.0;
    shadow.spread = 0.3;
    let effect = Effect::DropShadow(shadow);
    let legacy = program(&effect, &doc.global_light, false).key;
    layer.effects.items.push(effect.clone());
    doc.layers.push(layer.clone());
    let key = |d: &Document| {
        let plan = crate::plan::plan(d).unwrap();
        let f = &plan.fx[0];
        let shadow = program_for(d, f, &effect);
        let reads = plan.passes.iter().filter_map(|p| p.map.as_ref()).filter(|m| m.item == 0).map(|m| m.map + 1);
        assert_eq!(reads.max(), Some(shadow.maps));
        shadow.key
    };
    let raster = key(&doc);
    assert_ne!(raster, legacy);
    // A transparent backdrop selects a different mask. A linear combination
    // of a few cached renders cannot reconstruct the result for all backdrops.
    let plan = crate::plan::plan(&doc).unwrap();
    assert!(plan.passes.iter().any(|p| p.kernel == Kernel::FxPaint && !crate::suffix::affine_in_backdrop(p)));
    doc.layers[0].fill_opacity = 0.5;
    assert_eq!(key(&doc), legacy);
    doc.layers[0] = layer.clone();
    doc.layers[0].mask = Some(photocraft_doc::LayerMask::reveal_all());
    assert_eq!(key(&doc), legacy);
    doc.layers[0] = layer.clone();
    doc.layers[0].effects.items.push(Effect::Stroke(photocraft_doc::StrokeFx {
        common: FxCommon::new(BlendMode::Normal, 1.0),
        paint: photocraft_doc::FxPaint::Color(photocraft_color::Color::WHITE),
        position: photocraft_doc::StrokePosition::Outside,
        size: 3.5,
        overprint: false,
    }));
    assert_eq!(key(&doc), legacy);
    let mut child = Layer::raster("clipped", doc.pixel_format());
    child.surface_mut().unwrap().fill_rect(Rect::new(11, 11, 14, 14), &[1.0; 4]);
    child.clipped = true;
    doc.layers[0] = Layer::group("nested", vec![layer.clone(), child]);
    assert_eq!(key(&doc), legacy);
    doc.layers[0].children_mut().unwrap()[1].visible = false;
    assert_eq!(key(&doc), raster);
    doc.layers[0] = layer.clone();
    doc.layers[0].clipped = true;
    layer.effects.items.clear();
    doc.layers.insert(0, layer.clone());
    assert_eq!(key(&doc), legacy);
    let mut group = Layer::group("group", vec![layer]);
    group.blend = BlendMode::Normal;
    group.effects.items.push(effect.clone());
    doc.layers = vec![group].into();
    assert_eq!(key(&doc), legacy);
}

/// Filled-shape identity survives integer moves, including fractional anchors and handles.
#[test]
fn filled_shape_key_preserves_translation_but_detects_deformation() {
    use photocraft_doc::{Fill, Path, ShapeLayer, Subpath};
    let mut layer = Layer::new(
        "shape",
        LayerContent::Shape(ShapeLayer {
            path: Path::new(vec![Subpath::polygon(&[(20.0, 20.0), (70.0, 20.0), (70.0, 60.0), (20.0, 60.0)])]),
            fill: Some(Fill::Solid(photocraft_color::Color::WHITE)),
            ..Default::default()
        }),
    );
    let canvas = Rect::new(0, 0, 200, 200);
    let before = shape_key(&layer, canvas);
    let LayerContent::Shape(shape) = &mut layer.content else { unreachable!() };
    shape.path = shape.path.transform(&photocraft_geom::Affine::translate(13.0, 7.0));
    assert_eq!(before, shape_key(&layer, canvas));
    let LayerContent::Shape(shape) = &mut layer.content else { unreachable!() };
    shape.path.subpaths[0].knots[1].anchor.x += 3.0;
    assert_ne!(before, shape_key(&layer, canvas));

    let LayerContent::Shape(shape) = &mut layer.content else { unreachable!() };
    shape.path = Path::new(vec![Subpath::polygon(&[(0.1, 0.2), (0.3, 0.2), (0.3, 1.7), (0.1, 1.7)])]);
    shape.path.subpaths[0].knots[1].out_ctrl = photocraft_geom::Point::new(0.45, 0.65);
    let original = shape.path.clone();
    let before = shape_key(&layer, canvas);
    for (dx, dy) in [(1.0, 1.0), (-13.0, 7.0), (100_000.0, -100_000.0)] {
        let LayerContent::Shape(shape) = &mut layer.content else { unreachable!() };
        shape.path = original.transform(&photocraft_geom::Affine::translate(dx, dy));
        assert_eq!(before, shape_key(&layer, canvas), "fractional path translated by {dx}, {dy}");
    }
    let LayerContent::Shape(shape) = &mut layer.content else { unreachable!() };
    shape.path.subpaths[0].knots[1].out_ctrl.x += 0.01;
    assert_ne!(before, shape_key(&layer, canvas), "a handle deformation invalidates the key");
}

#[test]
fn programs_key_on_geometry_not_colour() {
    let light = GlobalLight::default();
    let Effect::DropShadow(mut s) = Effect::default_drop_shadow() else { unreachable!() };
    let a = program(&Effect::DropShadow(s.clone()), &light, false);
    s.color = photocraft_color::Color::rgb(1.0, 0.0, 0.0);
    s.common = FxCommon::new(BlendMode::Screen, 0.3);
    let b = program(&Effect::DropShadow(s.clone()), &light, false);
    assert_eq!(a.key, b.key);
    s.size += 1.0;
    assert_ne!(a.key, program(&Effect::DropShadow(s), &light, false).key);
}

/// A styled group's effect shape follows its own vector mask and its children's Blend If and
/// Advanced Blending, so the cached shape must be rebuilt when any of them changes.
#[test]
fn group_key_follows_vector_mask_blend_if_and_advanced() {
    use photocraft_doc::{BlendRange, Knockout, Path, PixelFormat, Subpath, VectorMask};
    let light = GlobalLight::default();
    let group = Layer::group("g", vec![Layer::raster("child", PixelFormat::RGBA8)]);
    let base = group_key(&group, &light, &mut |_| {});

    let mask = |x: f64| VectorMask::new(Path::new(vec![Subpath::polygon(&[(x, 0.0), (x + 10.0, 0.0), (x + 10.0, 10.0)])]));
    let mut masked = group.clone();
    masked.vector_mask = Some(mask(0.0));
    let with_mask = group_key(&masked, &light, &mut |_| {});
    assert_ne!(base, with_mask, "adding the group's vector mask");
    masked.vector_mask = Some(mask(5.0));
    assert_ne!(with_mask, group_key(&masked, &light, &mut |_| {}), "moving the group's vector mask");

    fn child_mut(g: &mut Layer) -> &mut Layer {
        let LayerContent::Group(gr) = &mut g.content else { unreachable!() };
        &mut gr.children[0]
    }
    let mut blend_if = group.clone();
    child_mut(&mut blend_if).blend_if.ranges = vec![[BlendRange { black: [128, 128], white: [255, 255] }, BlendRange::FULL]];
    assert_ne!(base, group_key(&blend_if, &light, &mut |_| {}), "a child's Blend If");

    let mut advanced = group.clone();
    child_mut(&mut advanced).advanced.knockout = Knockout::Deep;
    assert_ne!(base, group_key(&advanced, &light, &mut |_| {}), "a child's Advanced Blending");
}

#[test]
fn windows_grow_by_reach_and_temps_are_reused() {
    let light = GlobalLight::default();
    let Effect::DropShadow(mut s) = Effect::default_drop_shadow() else { unreachable!() };
    s.spread = 0.5;
    let p = program(&Effect::DropShadow(s), &light, false);
    let region = Rect::new(-100, -100, 1000, 1000);
    let d = Rect::new(0, 0, 10, 10);
    let fr = |_| 5;
    let w = p.windows(d, region, &fr);
    let last = *w.last().unwrap();
    assert!(last.contains_rect(&d.inflate(7)), "{last:?}");
    // Earlier stages need at least as much as later ones read.
    assert!(w[0].width() >= last.width());
    let (t, n) = p.temps();
    assert!(n <= 3, "{n} temporaries for {} stages", p.stages.len());
    assert!(t.last().unwrap().is_none());
}

/// A distance field computed in bands from grown windows equals the whole-region field
/// wherever it is within its reach (the property incremental updates rely on).
#[test]
fn banded_fields_match_whole_region_within_reach() {
    let region = Rect::new(-20, -10, 300, 290);
    let (w, h) = (region.width() as usize, region.height() as usize);
    let mut shape = vec![0.0f32; w * h];
    for y in 0..h {
        for x in 0..w {
            let (fx, fy) = (x as f32 - 150.0, y as f32 - 140.0);
            let r = (fx * fx + fy * fy).sqrt() + 8.0 * (fy * 0.07).sin() * (fx * 0.05).cos();
            shape[y * w + x] = (90.0 - r).clamp(0.0, 1.0) * if (x / 13 + y / 17) % 5 == 0 { 0.6 } else { 1.0 };
        }
    }
    for kind in [
        FieldKind::Outside,
        FieldKind::Inside,
        FieldKind::BevelOutside,
        FieldKind::BevelInside,
        FieldKind::ChokeInside,
        FieldKind::StrokeOutside,
        FieldKind::StrokeInside,
        FieldKind::StrokeInsideRaster,
        FieldKind::StrokeOutsideExact,
        FieldKind::StrokeOutsideVector,
        FieldKind::StrokeOutsideVectorChamfer,
    ] {
        let reach = 9;
        let whole = photocraft_compose::effects::distance_field(kind, shape.clone(), w, h, reach as f32);
        let banded = field(kind, reach, &shape, region, region);
        let part = Rect::new(40, 30, 170, 120);
        let partial = field(kind, reach, &shape, region, part);
        for (i, (a, b)) in whole.iter().zip(&banded).enumerate() {
            if a.min(*b) < reach as f32 {
                assert!((a - b).abs() < 1e-5, "{kind:?} at {i}: {a} vs {b}");
            }
        }
        for (i, b) in partial.iter().enumerate() {
            let (x, y) = (part.x0 + (i % part.width() as usize) as i32, part.y0 + (i / part.width() as usize) as i32);
            let a = whole[(y - region.y0) as usize * w + (x - region.x0) as usize];
            if a.min(*b) < reach as f32 {
                assert!((a - b).abs() < 1e-5, "{kind:?} at ({x},{y}): {a} vs {b}");
            }
        }
    }
}
#[test]
fn windowed_bevel_fields_match_whole_region_on_anti_aliased_edges() {
    // The bevel fields read the edge pixels around the foot of the perpendicular and take the
    // direction of each from its neighbours, so the halo of a part of the region has to cover all of
    // that. A wide bar with clean anti-aliased edges (almost along the 128 row bands the other
    // fields use, across them and at an angle) puts sharp edge pixels where bands would meet and
    // inside the partial window. The whole region is one window, so it is exactly the CPU's field.
    let region = Rect::new(-20, -10, 300, 290);
    let (w, h) = (region.width() as usize, region.height() as usize);
    let part = Rect::new(40, 30, 170, 120);
    let mut too_small_noticed = false;
    for deg in [1.5f32, 5.0, 30.0, 88.5] {
        let (sn, cs) = deg.to_radians().sin_cos();
        let inside = |x: f32, y: f32| {
            let (u, v) = ((x - 150.0) * cs + (y - 128.3) * sn, -(x - 150.0) * sn + (y - 128.3) * cs);
            u.abs() <= 140.0 && v.abs() <= 60.0
        };
        let mut shape = vec![0.0f32; w * h];
        for y in 0..h {
            for x in 0..w {
                let hits = (0..64).filter(|k| inside(x as f32 + ((k % 8) as f32 + 0.5) / 8.0, y as f32 + ((k / 8) as f32 + 0.5) / 8.0)).count();
                shape[y * w + x] = hits as f32 / 64.0;
            }
        }
        for reach in [9, 24] {
            for kind in [FieldKind::BevelInside, FieldKind::BevelOutside] {
                let whole = photocraft_compose::effects::distance_field(kind, shape.clone(), w, h, reach as f32);
                let differs = |part_field: &[f32], out: Rect| {
                    let ow = out.width() as usize;
                    part_field
                        .iter()
                        .enumerate()
                        .filter(|&(i, b)| {
                            let (x, y) = (out.x0 + (i % ow) as i32, out.y0 + (i / ow) as i32);
                            let a = whole[(y - region.y0) as usize * w + (x - region.x0) as usize];
                            a.min(*b) < reach as f32 && (a - b).abs() > 1e-5
                        })
                        .count()
                };
                let all = field(kind, reach, &shape, region, region);
                assert!(
                    all.iter().zip(&whole).all(|(a, b)| a.to_bits() == b.to_bits()),
                    "{kind:?}, {deg} deg, reach {reach}: the whole region is not the CPU's field"
                );
                assert_eq!(
                    differs(&field(kind, reach, &shape, region, part), part),
                    0,
                    "{kind:?}, {deg} deg, reach {reach}: partial window differs from whole"
                );
                // The test can see a halo that is too small: two rows past the part is not enough.
                too_small_noticed |= differs(&field_banded(kind, reach, &shape, region, part, 2), part) > 0;
            }
        }
    }
    assert!(too_small_noticed, "a 2 row halo went unnoticed, so this test guards nothing");
}

/// Both bevel fields from one window (sharp edges found once) are bit for bit the fields
/// computed one at a time, over the whole region and over a part of it.
#[test]
fn paired_bevel_fields_equal_the_fields_one_at_a_time() {
    let region = Rect::new(-20, -10, 300, 290);
    let (w, h) = (region.width() as usize, region.height() as usize);
    let mut shape = vec![0.0f32; w * h];
    for y in 0..h {
        for x in 0..w {
            let (fx, fy) = (x as f32 - 150.0, y as f32 - 140.0);
            let r = (fx * fx + fy * fy).sqrt() + 8.0 * (fy * 0.07).sin() * (fx * 0.05).cos();
            shape[y * w + x] = (90.0 - r).clamp(0.0, 1.0) * if (x / 13 + y / 17) % 5 == 0 { 0.6 } else { 1.0 };
        }
    }
    let bits = |v: &[f32]| v.iter().map(|x| x.to_bits()).collect::<Vec<_>>();
    for reach in [3, 9, 40] {
        for out in [region, Rect::new(40, 30, 170, 120), Rect::new(-20, 200, 300, 290)] {
            let [inside, outside] = bevel_fields(reach, &shape, region, out);
            assert_eq!(bits(&inside), bits(&field(FieldKind::BevelInside, reach, &shape, region, out)), "inside, reach {reach}, {out:?}");
            assert_eq!(bits(&outside), bits(&field(FieldKind::BevelOutside, reach, &shape, region, out)), "outside, reach {reach}, {out:?}");
            // The banded path (wasm) pairs them per band the same way.
            let halo = field_radius(FieldKind::BevelInside, reach) + 1;
            let banded =
                fields_in_windows(false, &shape, region, out, halo, |s, w, h| photocraft_compose::effects::bevel_distance_fields(s, w, h, reach as f32));
            for (k, kind) in [FieldKind::BevelInside, FieldKind::BevelOutside].into_iter().enumerate() {
                let [one] =
                    fields_in_windows(false, &shape, region, out, halo, |s, w, h| [photocraft_compose::effects::distance_field(kind, s, w, h, reach as f32)]);
                assert_eq!(bits(&banded[k]), bits(&one), "banded {kind:?}, reach {reach}, {out:?}");
            }
        }
    }
}

/// #3646: a stroke's outer edge is the fitted 5 × 5 chamfer while it is narrow and the exact
/// Euclidean transform once it is wide — the chamfer's octagon facets a wide stroke. The GPU
/// builds it from the field its width picks (`stroke_outside_exact`), while the spread of drop
/// shadows and softer outer glows keeps the chamfer field (fitted to Photoshop, #224) — so
/// routing a wide stroke through the chamfer, or a shadow through the exact field, fails here.
#[test]
fn a_stroke_uses_the_chamfer_narrow_and_the_exact_field_wide() {
    use photocraft_color::{BlendMode, Color};
    use photocraft_doc::{FxCommon, FxPaint, StrokeFx, StrokePosition};
    let light = GlobalLight::default();
    let stroke = |size, position| {
        Effect::Stroke(StrokeFx { common: FxCommon::new(BlendMode::Normal, 1.0), size, position, paint: FxPaint::Color(Color::BLACK), overprint: false })
    };
    // Narrow (< STROKE_CHAMFER_MAX): the chamfer, exactly as before #3646.
    let narrow = program(&stroke(6.0, StrokePosition::Outside), &light, false);
    assert!(narrow.fields.iter().any(|(k, _)| *k == FieldKind::StrokeOutside), "a narrow raster outside stroke keeps the chamfer: {:?}", narrow.fields);
    assert!(!narrow.fields.iter().any(|(k, _)| *k == FieldKind::StrokeOutsideExact), "…not the exact field: {:?}", narrow.fields);
    // Wide: the exact transform.
    let wide = program(&stroke(40.0, StrokePosition::Outside), &light, false);
    assert!(
        wide.fields.iter().any(|(k, _)| *k == FieldKind::StrokeOutsideExact),
        "a wide raster outside stroke needs the exact outer field: {:?}",
        wide.fields
    );
    assert!(!wide.fields.iter().any(|(k, _)| *k == FieldKind::StrokeOutside), "…not the chamfer field: {:?}", wide.fields);
    // A shape layer's outline stroke follows the same width rule; the inside edge keeps the chamfer.
    let vector_narrow = program(&stroke(6.0, StrokePosition::Outside), &light, true);
    assert!(vector_narrow.fields.iter().any(|(k, _)| *k == FieldKind::StrokeOutsideVectorChamfer), "{:?}", vector_narrow.fields);
    let vector_wide = program(&stroke(40.0, StrokePosition::Outside), &light, true);
    assert!(vector_wide.fields.iter().any(|(k, _)| *k == FieldKind::StrokeOutsideVector), "{:?}", vector_wide.fields);
    let inner = program(&stroke(40.0, StrokePosition::Inside), &light, false);
    assert!(inner.fields.iter().any(|(k, _)| *k == FieldKind::StrokeInsideRaster), "{:?}", inner.fields);
    // The shadow / softer-glow spread is unchanged: still the chamfer.
    let Effect::DropShadow(mut s) = Effect::default_drop_shadow() else { unreachable!() };
    s.spread = 0.5;
    let shadow = program(&Effect::DropShadow(s), &light, false);
    assert!(shadow.fields.iter().any(|(k, _)| *k == FieldKind::StrokeOutside), "the shadow spread keeps the chamfer: {:?}", shadow.fields);
}

/// Cached shapes and group keys reserve tile addresses without keeping pixels (#4530):
/// damage still tells a replaced tile from an unchanged one, and a dropped tile's pixels
/// are freed although the entry remembers it.
#[test]
fn shape_tiles_and_group_pins_hold_addresses_not_pixels() {
    use photocraft_color::{ColorMode, PixelFormat, SampleType};
    let fmt = PixelFormat::new(ColorMode::Rgb, SampleType::U8, true);
    let mut s = Surface::new(fmt);
    // A ramp, so no two tiles share their pixels.
    for x in 0..600 {
        let v = x as f32 / 600.0;
        s.fill_rect(Rect::new(x, 0, x + 1, 300), &[v, 0.2, 0.9, 1.0]);
    }
    let first = s.tiles().find(|(c, _)| c.tx == 0 && c.ty == 0).map(|(_, t)| t.clone()).unwrap();
    assert_eq!(Arc::strong_count(&first), 2);
    let old = snapshot(&s);
    assert_eq!(Arc::strong_count(&first), 2, "the snapshot adds no strong reference");
    assert!(damage(&old, &s).is_empty());
    s.fill_rect(Rect::new(0, 0, 4, 4), &[0.0, 0.0, 0.0, 1.0]);
    let origin = s.tiles().map(|(c, _)| *c).find(|c| c.tx == 0 && c.ty == 0).unwrap();
    assert_eq!(damage(&old, &s), origin.rect(), "only the edited tile");
    drop(first);
    assert!(old.values().any(|w| w.strong_count() == 0), "the replaced tile's pixels are freed");

    let child = Layer::new("c", LayerContent::Raster(s));
    let n = child.surface().map_or(0, |s| s.tile_count());
    let group = Layer::group("g", vec![child]);
    let mut pins = Vec::new();
    let key = group_key(&group, &GlobalLight::default(), &mut |t| pins.push(Arc::downgrade(t)));
    assert_eq!(key, group_key(&group, &GlobalLight::default(), &mut |_| {}), "pinning doesn't change the key");
    assert_eq!(pins.len(), n);
    drop(group);
    assert!(pins.iter().all(|w| w.strong_count() == 0), "a group's pins keep none of its pixels");
}

#[test]
fn bands_end_at_the_coordinate_ceiling() {
    let r = Rect::new(0, i32::MAX - 100, 8, i32::MAX);
    let bands = super::bands(r, 64);
    assert_eq!(bands.len(), 2, "{bands:?}");
    assert_eq!((bands[0].y0, bands[0].y1, bands[1].y1), (i32::MAX - 100, i32::MAX - 36, i32::MAX));
    assert_eq!(super::bands(Rect::new(0, 0, 8, 10), 0).len(), 10, "a zero step still makes progress");
}

/// #14951: the GPU's Outer Glow program takes the same sub-pixel source offset as the CPU's
/// `glow_map` - without a device, by asking what stages the effect builds. Only the measured gate
/// (Anti-aliased on, Gaussian contour, the outer Softer path) adds the stage; the Precise
/// technique, the Inner Glow (#14927) and an unmeasured contour keep today's stages.
#[test]
fn anti_aliased_outer_glow_shifts_the_map_stage() {
    use photocraft_doc::{Contour, FxCommon, FxPaint, Glow, GlowSource, GlowTechnique};
    let pts: [(f32, f32); 11] = [
        (0.0, 0.0),
        (0.117, 0.023),
        (0.172, 0.055),
        (0.234, 0.117),
        (0.305, 0.234),
        (0.383, 0.414),
        (0.523, 0.688),
        (0.617, 0.812),
        (0.703, 0.891),
        (0.805, 0.953),
        (1.0, 1.0),
    ];
    let gaussian = Contour::Custom {
        name: "Gaussian".into(),
        points: pts.iter().map(|(input, output)| photocraft_doc::adjust::CurvePoint { input: *input, output: *output }).collect(),
        corners: (0..pts.len()).map(|i| i > 0 && i < pts.len() - 1).collect(),
    };
    let glow = |anti_aliased: bool, contour: Contour, technique: GlowTechnique| Glow {
        common: FxCommon::new(BlendMode::Normal, 1.0),
        paint: FxPaint::Color(photocraft_color::Color::BLACK),
        technique,
        spread: 0.0,
        size: 10.0,
        contour,
        anti_alias: anti_aliased,
        range: 0.5,
        jitter: 0.0,
        noise: 0.0,
        source: GlowSource::Edge,
    };
    fn shift_stages(p: &MapProgram) -> Vec<&Stage> {
        p.stages.iter().filter(|s| s.kernel == Kernel::MShift).collect()
    }
    let light = GlobalLight::default();
    let aa = photocraft_compose::effects::aa_shift(true, &gaussian, 10.0, 0.0);
    assert_eq!(aa, -1.0 / 3.0, "the CPU offset the GPU has to copy at the measured Size 10, Spread 0");
    // An outer Softer glow at Spread 0 normally builds no shift stage at all.
    let off = program(&Effect::OuterGlow(glow(false, gaussian.clone(), GlowTechnique::Softer)), &light, false);
    assert_eq!(shift_stages(&off).len(), 0, "an outer glow without Anti-aliased takes no shift stage");
    let on = program(&Effect::OuterGlow(glow(true, gaussian.clone(), GlowTechnique::Softer)), &light, false);
    assert_eq!(shift_stages(&on).len(), 1, "the Anti-aliased outer glow adds exactly its sub-pixel shift stage");
    assert_eq!(shift_stages(&on)[0].p0, [aa, aa, 0.0, 0.0], "the shift stage must carry the CPU's sub-pixel source offset (no invert, 0 outside)");
    assert!(
        shift_stages(&on)[0].radius >= 1,
        "a sub-pixel shift reads the tap beyond its base, so the stage radius must cover it: {}",
        shift_stages(&on)[0].radius
    );
    assert_ne!(on.key, off.key, "the flag has to invalidate the cached program");
    // Unmeasured cases keep today's stages.
    let linear = program(&Effect::OuterGlow(glow(true, Contour::Linear, GlowTechnique::Softer)), &light, false);
    assert_eq!(shift_stages(&linear).len(), 0, "a Linear-contour outer glow still ignores Anti-aliased (#14951 leaves that contour unmeasured)");
    let precise_on = program(&Effect::OuterGlow(glow(true, gaussian.clone(), GlowTechnique::Precise)), &light, false);
    let precise_off = program(&Effect::OuterGlow(glow(false, gaussian.clone(), GlowTechnique::Precise)), &light, false);
    assert_eq!(precise_on.key, precise_off.key, "the Precise technique still ignores Anti-aliased (#14951 leaves it unmeasured)");
    let inner_on = program(&Effect::InnerGlow(glow(true, gaussian.clone(), GlowTechnique::Softer)), &light, false);
    let inner_off = program(&Effect::InnerGlow(glow(false, gaussian, GlowTechnique::Softer)), &light, false);
    assert_eq!(inner_on.key, inner_off.key, "the Inner Glow still ignores Anti-aliased (#14927 is its own item)");
    assert_eq!(shift_stages(&inner_on).len(), 1, "the inner glow keeps its one (invert) stage");
    assert_eq!(shift_stages(&inner_on)[0].p0, [0.0, 0.0, 0.0, 1.0], "and that stage stays the identity shift");
}

/// #14951 review: the GPU's gate is the CPU's rule, including its two degenerate neighbours. At
/// Size 1, and at Size 2 with Spread 50 %, the blur the map gets has width 1, which is the
/// identity, so a sub-pixel source offset would be the entire map; at any Spread that dilates the
/// CPU recomputes its distance field on the offset map while this builder hands `dilate` a
/// whole-pixel `StrokeOutside` field of the unshifted shape with no field shift at all. In every
/// one of those the program must be the Anti-aliased-off program, stages and key included. Away
/// from the degeneracies the offset follows the inputs, not the measured Size 10.
#[test]
fn anti_aliased_outer_glow_stage_follows_the_measured_geometry() {
    use photocraft_doc::{Contour, FxCommon, FxPaint, Glow, GlowSource, GlowTechnique};
    let pts: [(f32, f32); 11] = [
        (0.0, 0.0),
        (0.117, 0.023),
        (0.172, 0.055),
        (0.234, 0.117),
        (0.305, 0.234),
        (0.383, 0.414),
        (0.523, 0.688),
        (0.617, 0.812),
        (0.703, 0.891),
        (0.805, 0.953),
        (1.0, 1.0),
    ];
    let gaussian = || Contour::Custom {
        name: "Gaussian".into(),
        points: pts.iter().map(|(input, output)| photocraft_doc::adjust::CurvePoint { input: *input, output: *output }).collect(),
        corners: (0..pts.len()).map(|i| i > 0 && i < pts.len() - 1).collect(),
    };
    let glow = |size: f32, spread: f32, anti_aliased: bool| Glow {
        common: FxCommon::new(BlendMode::Normal, 1.0),
        paint: FxPaint::Color(photocraft_color::Color::BLACK),
        technique: GlowTechnique::Softer,
        spread,
        size,
        contour: gaussian(),
        anti_alias: anti_aliased,
        range: 0.5,
        jitter: 0.0,
        noise: 0.0,
        source: GlowSource::Edge,
    };
    // An outer Softer glow normally builds no shift stage at all: this is the stage the flag adds.
    let shifts_key = |e: &Effect| -> (Vec<[f32; 4]>, u64) {
        let p = program(e, &GlobalLight::default(), false);
        (p.stages.iter().filter(|s| s.kernel == Kernel::MShift).map(|s| s.p0).collect(), p.key)
    };
    for (size, spread, what) in [
        (1.0, 0.0, "Size 1 (blur width 1: the identity)"),
        (2.0, 0.5, "Size 2 Spread 50 % (blur width 1)"),
        (10.0, 0.5, "Size 10 Spread 50 % (the CPU dilates an offset map, the GPU a whole-pixel field)"),
        (10.0, 0.05, "Size 10 Spread 5 % (dilates 1 px too)"),
    ] {
        let on = shifts_key(&Effect::OuterGlow(glow(size, spread, true)));
        let off = shifts_key(&Effect::OuterGlow(glow(size, spread, false)));
        assert_eq!(on, off, "the {what} outer glow program moved with Anti-aliased: on {:?}, off {:?}", on.0, off.0);
    }
    // Away from the degeneracies the rule is in the inputs: Size 1.5 and Size 20 take the offset
    // exactly as the measured Size 10 does, and so does a Spread that dilates nothing.
    for size in [1.2, 1.5, 2.0, 3.0, 20.0] {
        let (p0, _) = shifts_key(&Effect::OuterGlow(glow(size, 0.0, true)));
        assert_eq!(p0, vec![[-1.0 / 3.0, -1.0 / 3.0, 0.0, 0.0]], "Size {size} at Spread 0 must carry the CPU's sub-pixel offset");
    }
    let thin = shifts_key(&Effect::OuterGlow(glow(10.0, 0.04, true)));
    assert_eq!(thin.0, vec![[-1.0 / 3.0, -1.0 / 3.0, 0.0, 0.0]], "Spread 4 % dilates nothing (round(0.4) = 0), so the map shape is the measured one");
    let thin_off = shifts_key(&Effect::OuterGlow(glow(10.0, 0.04, false)));
    assert_eq!(thin_off.0.len(), 0, "and that program has no shift stage with the flag off");
    assert_ne!(thin.1, thin_off.1, "the flag still invalidates that program's key");
}

#[test]
fn group_key_tracks_uncached_shape_alignment() {
    use photocraft_doc::ShapeLayer;
    let mut group = Layer::group("g", vec![Layer::new("shape", LayerContent::Shape(ShapeLayer::default()))]);
    let light = GlobalLight::default();
    let before = group_key(&group, &light, &mut |_| {});
    let LayerContent::Group(g) = &mut group.content else { unreachable!() };
    let LayerContent::Shape(sh) = &mut g.children[0].content else { unreachable!() };
    sh.use_aligned_rendering = true;
    assert_ne!(before, group_key(&group, &light, &mut |_| {}));
}

/// #14933: the Size 1 Inner Shadow program convolves the ¼–½–¼ taps the CPU's `shadow_map`
/// applies, instead of dropping the identity width-1 blur, so both compositors build the same map.
/// A Size 6 inner shadow still takes the tent of its own size, untouched.
#[test]
fn size_one_inner_shadow_convolves_the_cpus_kernel() {
    use crate::plan::Kernel;
    let light = GlobalLight::default();
    let Effect::DropShadow(mut s) = Effect::default_drop_shadow() else { unreachable!() };
    s.distance = 0.0;
    s.spread = 0.0;
    let mut blurs = |size: f32| {
        s.size = size;
        program(&Effect::InnerShadow(s.clone()), &light, false)
            .stages
            .into_iter()
            .filter(|st| st.kernel == Kernel::MBlur)
            .map(|st| (st.radius, st.lut.map(|l| (*l).clone()).unwrap_or_default()))
            .collect::<Vec<_>>()
    };
    let one = blurs(1.0);
    assert_eq!(one.len(), 2, "two separable passes over the Size 1 inner shadow map");
    let (r1, w1) = photocraft_compose::effects::size_one_kernel();
    for (radius, lut) in &one {
        assert_eq!(*radius, r1, "the Size 1 kernel radius");
        assert_eq!(lut.as_slice(), w1.as_slice(), "the taps the CPU map applies");
    }
    let (r6, w6) = photocraft_compose::effects::tent_kernel(6.0);
    let six = blurs(6.0);
    assert_eq!(six.len(), 2, "a Size 6 inner shadow still blurs twice");
    for (radius, lut) in &six {
        assert_eq!(*radius, r6);
        assert_eq!(lut.as_slice(), w6.as_slice(), "Size 6 stays on the tent");
    }
}

/// #14950: the Size 1 Outer Glow program convolves the ¼–½–¼ taps the CPU's `glow_map` applies,
/// instead of dropping the identity width-1 blur, so both compositors build the same map. A Size 10
/// outer glow still takes the tent of its size, and a Size 1 Inner Glow takes the same published
/// taps through main's own #14924 branch, untouched by this one.
#[test]
fn size_one_outer_glow_convolves_the_cpus_kernel() {
    use crate::plan::Kernel;
    use photocraft_doc::{FxPaint, Glow, GlowSource, GlowTechnique};
    let light = GlobalLight::default();
    let softer = |size: f32| Glow {
        common: FxCommon::new(BlendMode::Normal, 1.0),
        paint: FxPaint::Color(photocraft_color::Color::BLACK),
        technique: GlowTechnique::Softer,
        spread: 0.0,
        size,
        contour: Contour::Linear,
        anti_alias: false,
        range: 0.5,
        jitter: 0.0,
        noise: 0.0,
        source: GlowSource::Edge,
    };
    let blurs = |e: &Effect| {
        program(e, &light, false)
            .stages
            .iter()
            .filter(|st| st.kernel == Kernel::MBlur)
            .map(|st| (st.radius, st.lut.clone().map(|l| (*l).clone()).unwrap_or_default()))
            .collect::<Vec<_>>()
    };
    let one = blurs(&Effect::OuterGlow(softer(1.0)));
    assert_eq!(one.len(), 2, "two separable passes over the Size 1 outer glow map");
    let (r1, w1) = photocraft_compose::effects::size_one_kernel();
    for (radius, lut) in &one {
        assert_eq!(*radius, r1, "the Size 1 kernel radius");
        assert_eq!(lut.as_slice(), w1.as_slice(), "the taps the CPU map applies");
    }
    let (r10, w10) = photocraft_compose::effects::tent_kernel(10.0);
    let ten = blurs(&Effect::OuterGlow(softer(10.0)));
    assert_eq!(ten.len(), 2, "a Size 10 outer glow still blurs twice");
    for (radius, lut) in &ten {
        assert_eq!(*radius, r10);
        assert_eq!(lut.as_slice(), w10.as_slice(), "Size 10 stays on the tent");
    }
    let inner1 = blurs(&Effect::InnerGlow(softer(1.0)));
    assert_eq!(inner1.len(), 2, "main's #14924 arm: a Size 1 inner glow now blurs with the Size 1 taps");
    for (radius, lut) in &inner1 {
        assert_eq!(*radius, r1);
        assert_eq!(lut.as_slice(), w1.as_slice(), "the inner Size 1 program takes the same published taps");
    }
}

/// The same outer glow uses whole windows only in the RGB8 byte program.
/// Every excluded program retains both fractional reach and centred taps.
#[test]
fn outer_softer_glow_spread_limits_whole_windows_to_byte_masks() {
    use crate::plan::Kernel;
    use photocraft_doc::{FxPaint, Glow, GlowSource, GlowTechnique};
    let light = GlobalLight::default();
    let softer = |size: f32, spread: f32, contour: Contour| Glow {
        common: FxCommon::new(BlendMode::Normal, 1.0),
        paint: FxPaint::Color(photocraft_color::Color::BLACK),
        technique: GlowTechnique::Softer,
        spread,
        size,
        contour,
        anti_alias: false,
        range: 0.75,
        jitter: 0.0,
        noise: 0.0,
        source: GlowSource::Edge,
    };
    let blurs = |e: &Effect, rgb8| {
        program_with(e, &light, StrokeShape::Raster, &[], (0.0, 0.0), rgb8)
            .stages
            .iter()
            .filter(|st| st.kernel == Kernel::MBlur)
            .map(|st| (st.radius, st.lut.clone().map(|l| (*l).clone()).unwrap_or_default()))
            .collect::<Vec<_>>()
    };
    let check_width = |e: &Effect, width: f32, byte: Option<f32>, what: &str| {
        let (r, w) = photocraft_compose::effects::tent_kernel(width);
        let p = program_with(e, &light, StrokeShape::Raster, &[], (0.0, 0.0), true);
        // The continuous program is the two separable passes with the exact LUT; a byte
        // projection (builders.rs's rgb8 shadow arm) adds two LUT-free MBlur stages alongside it.
        let continuous: Vec<_> = p.stages.iter().filter(|st| st.kernel == Kernel::MBlur && st.lut.is_some()).collect();
        if r <= 0 {
            assert!(continuous.is_empty(), "{what}: width {width} is the identity blur, expected no MBlur pass, got {:?}", blurs(e, true));
        } else {
            assert_eq!(continuous.len(), 2, "{what}: two separable passes");
            assert_eq!(continuous[0].p0, [0.0, r as f32, 0.0, 0.0], "{what}: horizontal axis");
            assert_eq!(continuous[1].p0, [1.0, r as f32, 0.0, 0.0], "{what}: vertical axis");
            for st in &continuous {
                assert_eq!(st.radius, r, "{what}: kernel radius for width {width}");
                let lut = st.lut.as_ref().map(|l| (**l).clone()).unwrap_or_default();
                assert_eq!(lut.as_slice(), w.as_slice(), "{what}: taps for width {width}");
            }
        }
        let byte_passes: Vec<_> = p.stages.iter().enumerate().filter(|(_, st)| st.kernel == Kernel::MBlur && st.lut.is_none()).collect();
        let Some(n) = byte else {
            assert!(byte_passes.is_empty(), "{what}: no byte projection expected, got {byte_passes:?}");
            return;
        };
        assert_eq!(byte_passes.len(), 2, "{what}: two byte-mask axes");
        let (xi, x) = byte_passes[0];
        let (_, y) = byte_passes[1];
        let radius = (n - 1.0) as i32;
        assert_eq!(x.p0, [0.0, n - 1.0, 1.0, 0.0], "{what}: horizontal byte window");
        assert_eq!(y.p0, [1.0, n - 1.0, 1.0, 0.0], "{what}: vertical byte window");
        for st in [x, y] {
            assert_eq!(st.radius, radius, "{what}: byte window radius");
            assert!(st.lut.is_none(), "{what}: byte windows carry no LUT");
        }
        assert_eq!(x.out, None, "{what}: the horizontal byte pass is a temporary");
        assert_eq!(y.a, Some(In::Val(xi)), "{what}: the vertical byte pass reads the horizontal one");
        assert_eq!(y.out, Some(1), "{what}: the vertical byte pass writes the byte mask");
        let spread = match x.a {
            Some(In::Val(k)) => p.stages.get(k),
            _ => None,
        };
        assert!(spread.is_some_and(|st| st.kernel == Kernel::MDilate), "{what}: both projections start at the same dilated spread");
        assert!(p.stages.iter().any(|st| st.kernel == Kernel::MFinish && st.out == Some(0)), "{what}: the continuous map is still written");
        assert_eq!(p.maps, 2, "{what}: continuous and byte maps are both kept");
    };
    let shared = |size: f32, spread: f32| photocraft_compose::effects::spread_split(size, spread).1;
    for (spread, width) in [(0.25, 13_i32), (0.24, 14)] {
        let effect = Effect::OuterGlow(softer(18.0, spread, Contour::Linear));
        let fractional = photocraft_compose::effects::tent_kernel(shared(18.0, spread));
        assert_eq!(blurs(&effect, false), vec![fractional; 2]);
        let radius = width - 1;
        let taps: Vec<_> = (-radius..=radius).map(|i| (width - i.abs()) as f32 / (width * width) as f32).collect();
        assert_eq!(blurs(&effect, true), vec![(radius, taps); 2]);
    }
    // Guards: width stays spread_split's.
    check_width(&Effect::OuterGlow(softer(10.0, 0.6, Contour::Linear)), shared(10.0, 0.6), None, "whole product with subtraction roundoff");
    check_width(&Effect::OuterGlow(softer(10.0, 0.2, Contour::Linear)), shared(10.0, 0.2), None, "Size 10 Spread 20 % (whole product)");
    check_width(&Effect::OuterGlow(softer(18.0, 0.0, Contour::Linear)), shared(18.0, 0.0), None, "Size 18 Spread 0");
    check_width(&Effect::OuterGlow(softer(18.5, 0.25, Contour::Linear)), shared(18.5, 0.25), None, "fractional Size 18.5");
    check_width(&Effect::OuterGlow(softer(10.0, 0.04, Contour::Linear)), shared(10.0, 0.04), None, "Size 10 Spread 4 % (radius 0)");
    check_width(&Effect::OuterGlow(softer(3.0, 0.5, Contour::Linear)), shared(3.0, 0.5), None, "Size 3 Spread 50 % (degenerate width)");
    check_width(&Effect::OuterGlow(softer(1.0, 0.5, Contour::Linear)), shared(1.0, 0.5), None, "Size 1 Spread 50 %");
    check_width(&Effect::InnerGlow(softer(18.0, 0.25, Contour::Linear)), shared(18.0, 0.25), None, "inner glow Size 18 Spread 25 %");
    let cone = Contour::Custom {
        name: "Cone".into(),
        points: [(0.0, 0.0), (0.5, 1.0), (1.0, 0.0)].iter().map(|&(input, output)| photocraft_doc::adjust::CurvePoint { input, output }).collect(),
        corners: vec![],
    };
    check_width(&Effect::OuterGlow(softer(18.0, 0.25, cone)), shared(18.0, 0.25), None, "custom contour Size 18 Spread 25 %");
    // A shadow with the same Size and Spread keeps the shared width.
    let Effect::DropShadow(mut shadow) = Effect::default_drop_shadow() else { unreachable!() };
    shadow.distance = 0.0;
    shadow.size = 18.0;
    shadow.spread = 0.25;
    shadow.contour = Contour::Linear;
    shadow.anti_alias = false;
    check_width(&Effect::DropShadow(shadow), shared(18.0, 0.25), Some(14.0), "drop shadow Size 18 Spread 25 %");
}

/// The second review thread on this PR asks what the Size 1 branch does to semi-transparent and
/// anti-aliased source pixels, whose behaviour issue #14950 leaves unmeasured. The glow program
/// takes its kernel from the effect settings alone and reads only the layer's shape: no distance
/// field, no second input, so this side has nothing to gate a source-alpha rule on. Convolving the
/// published `size_one_kernel` over the reviewer's input (the issue's rectangle at alpha 0.5) the
/// way `fs_mblur` does lands on exactly the numbers the CPU's `size_one_blur` gives for the same
/// rectangle, pinned in compose `outer_glow_size_one_tests::size_one_at_half_alpha_adds_the_quarter_ramp_of_the_review`:
/// 0.125 on the first pixel above a half-alpha edge, 0.375 on the edge pixel, 0 two pixels out.
#[test]
fn size_one_kernel_convolve_matches_the_cpu_on_a_half_alpha_edge() {
    use photocraft_doc::{Glow, GlowSource, GlowTechnique};
    let (w, h) = (40usize, 30usize);
    let mut v = vec![0.0f32; w * h];
    for y in 5..25 {
        for x in 10..30 {
            v[y * w + x] = 0.5;
        }
    }
    let (r, taps) = photocraft_compose::effects::size_one_kernel();
    let r = i64::from(r);
    let (wi, hi) = (w as i64, h as i64);
    let at = |s: &[f32], x: i64, y: i64| -> f32 { if x < 0 || y < 0 || x >= wi || y >= hi { 0.0 } else { s[(y * wi + x) as usize] } };
    // Two separable passes with the published taps, zero outside the region: `fs_mblur`.
    let mut tmp = vec![0.0f32; v.len()];
    for y in 0..hi {
        for x in 0..wi {
            let mut acc = 0.0;
            for (i, tap) in taps.iter().enumerate() {
                acc += at(&v, x + i as i64 - r, y) * *tap;
            }
            tmp[(y * wi + x) as usize] = acc;
        }
    }
    let mut out = vec![0.0f32; v.len()];
    for y in 0..hi {
        for x in 0..wi {
            let mut acc = 0.0;
            for (i, tap) in taps.iter().enumerate() {
                acc += at(&tmp, x, y + i as i64 - r) * *tap;
            }
            out[(y * wi + x) as usize] = acc;
        }
    }
    assert_eq!(out[4 * w + 20], 0.125, "one pixel above a half-alpha edge, as on the CPU");
    assert_eq!(out[5 * w + 20], 0.375, "the half-alpha edge pixel itself, as on the CPU");
    assert_eq!(out[3 * w + 20], 0.0, "nothing two pixels out");
    // And the program really does read only the shape: a source-alpha gate would need a new input.
    let light = GlobalLight::default();
    let p = program(
        &Effect::OuterGlow(Glow {
            common: FxCommon::new(BlendMode::Normal, 1.0),
            paint: photocraft_doc::FxPaint::Color(photocraft_color::Color::BLACK),
            technique: GlowTechnique::Softer,
            spread: 0.0,
            size: 1.0,
            contour: Contour::Linear,
            anti_alias: false,
            range: 0.5,
            jitter: 0.0,
            noise: 0.0,
            source: GlowSource::Edge,
        }),
        &light,
        false,
    );
    assert!(p.fields.is_empty(), "the Size 1 Softer glow program asks for no distance field");
    assert!(
        p.stages.iter().all(|st| matches!(st.a, Some(In::Shape) | Some(In::Val(_)))),
        "every stage reads the layer shape or the previous stage, never a per-pixel alpha input"
    );
}

/// #14934: the GPU's Inner Shadow program takes the same sub-pixel source offset as the CPU's
/// `shadow_map` - without a device, by asking what stages the effect builds. The measured gate
/// (Anti-aliased on, Gaussian contour, the inner branch) is what adds the stage; a Linear contour
/// or a Drop Shadow keeps the program, and the program key, exactly as it was.
#[test]
fn anti_aliased_inner_shadow_shifts_the_map_stage() {
    use photocraft_doc::{Contour, FxCommon, Shadow};
    let pts: [(f32, f32); 11] = [
        (0.0, 0.0),
        (0.117, 0.023),
        (0.172, 0.055),
        (0.234, 0.117),
        (0.305, 0.234),
        (0.383, 0.414),
        (0.523, 0.688),
        (0.617, 0.812),
        (0.703, 0.891),
        (0.805, 0.953),
        (1.0, 1.0),
    ];
    let gaussian = Contour::Custom {
        name: "Gaussian".into(),
        points: pts.iter().map(|(input, output)| photocraft_doc::adjust::CurvePoint { input: *input, output: *output }).collect(),
        corners: (0..pts.len()).map(|i| i > 0 && i < pts.len() - 1).collect(),
    };
    let shadow = |anti_aliased: bool, contour: Contour| Shadow {
        common: FxCommon::new(BlendMode::Normal, 1.0),
        color: photocraft_color::Color::BLACK,
        angle: 0.0,
        use_global_light: false,
        distance: 0.0,
        spread: 0.0,
        size: 10.0,
        contour,
        anti_alias: anti_aliased,
        noise: 0.0,
        knocks_out: false,
    };
    fn shift_stages(p: &MapProgram) -> Vec<&Stage> {
        p.stages.iter().filter(|s| s.kernel == Kernel::MShift).collect()
    }
    let light = GlobalLight::default();
    let aa = photocraft_compose::effects::aa_shift(true, &gaussian, 10.0, 0.0);
    assert_eq!(aa, -1.0 / 3.0, "the CPU offset the GPU has to copy at the measured Size 10, Choke 0");
    // The inner branch always takes one shift stage: it is where `1 - alpha` happens. At Distance 0
    // without Anti-aliased that stage is the identity, and that is what must change.
    let off = program(&Effect::InnerShadow(shadow(false, gaussian.clone())), &light, false);
    assert_eq!(shift_stages(&off).len(), 1, "the inner branch keeps its one (identity) shift stage");
    assert_eq!(shift_stages(&off)[0].p0, [0.0, 0.0, 1.0, 1.0], "p0 = (dx, dy, outside, invert) at Distance 0, Anti-aliased off");
    let on = program(&Effect::InnerShadow(shadow(true, gaussian.clone())), &light, false);
    assert_eq!(shift_stages(&on).len(), 1, "the Anti-aliased inner shadow still builds one shift stage, not two");
    assert_eq!(shift_stages(&on)[0].p0, [aa, aa, 1.0, 1.0], "the shift stage must carry the CPU's sub-pixel source offset");
    assert!(
        shift_stages(&on)[0].radius >= 1,
        "a sub-pixel shift reads the tap beyond its base, so the stage radius must cover it: {}",
        shift_stages(&on)[0].radius
    );
    assert_ne!(on.key, off.key, "the flag has to invalidate the cached program");
    // Unmeasured cases keep today's stage: the contour gate is the CPU's.
    let linear = program(&Effect::InnerShadow(shadow(true, Contour::Linear)), &light, false);
    assert_eq!(shift_stages(&linear)[0].p0, [0.0, 0.0, 1.0, 1.0], "a Linear inner shadow still ignores Anti-aliased (#14934 leaves that contour unmeasured)");
    // A Drop Shadow without Anti-aliased keeps its whole-pixel program: no shift at Distance 0.
    let drop_off = program(&Effect::DropShadow(shadow(false, gaussian)), &light, false);
    assert_eq!(shift_stages(&drop_off).len(), 0, "a Drop Shadow at Distance 0 without Anti-aliased takes no shift stage");
}

/// #14881: the GPU's Drop Shadow program takes the same sub-pixel source offset as the CPU's
/// `shadow_map`, on the same gate as the Inner Shadow: the Gaussian contour and a Size and Spread
/// whose map is a shift plus a blur wider than the identity. At Distance 0 the flag off builds no
/// shift stage at all; the flag on adds one carrying the offset (no invert, empty outside).
#[test]
fn anti_aliased_drop_shadow_shifts_the_map_stage() {
    use photocraft_doc::{Contour, FxCommon, Shadow};
    let pts: [(f32, f32); 11] = [
        (0.0, 0.0),
        (0.117, 0.023),
        (0.172, 0.055),
        (0.234, 0.117),
        (0.305, 0.234),
        (0.383, 0.414),
        (0.523, 0.688),
        (0.617, 0.812),
        (0.703, 0.891),
        (0.805, 0.953),
        (1.0, 1.0),
    ];
    let gaussian = || Contour::Custom {
        name: "Gaussian".into(),
        points: pts.iter().map(|(input, output)| photocraft_doc::adjust::CurvePoint { input: *input, output: *output }).collect(),
        corners: (0..pts.len()).map(|i| i > 0 && i < pts.len() - 1).collect(),
    };
    let shadow = |size: f32, spread: f32, distance: f32, contour: Contour, anti_aliased: bool| Shadow {
        common: FxCommon::new(BlendMode::Multiply, 1.0),
        color: photocraft_color::Color::BLACK,
        angle: 0.0,
        use_global_light: false,
        distance,
        spread,
        size,
        contour,
        anti_alias: anti_aliased,
        noise: 0.0,
        knocks_out: false,
    };
    let shifts = |s: Shadow| -> (Vec<[f32; 4]>, u64) {
        let p = program(&Effect::DropShadow(s), &GlobalLight::default(), false);
        (p.stages.iter().filter(|s| s.kernel == Kernel::MShift).map(|s| s.p0).collect(), p.key)
    };
    let aa = photocraft_compose::effects::aa_shift(true, &gaussian(), 10.0, 0.0);
    assert_eq!(aa, -1.0 / 3.0, "the CPU offset the GPU has to copy at the measured Size 10, Spread 0");
    let off = shifts(shadow(10.0, 0.0, 0.0, gaussian(), false));
    let on = shifts(shadow(10.0, 0.0, 0.0, gaussian(), true));
    assert!(off.0.is_empty(), "a Drop Shadow at Distance 0 without Anti-aliased takes no shift stage: {:?}", off.0);
    assert_eq!(on.0, vec![[aa, aa, 0.0, 0.0]], "the Anti-aliased drop shadow must shift its source by the CPU's offset");
    assert_ne!(on.1, off.1, "the flag has to invalidate the cached program");
    // Distance 5 at angle 0: the whole-pixel light offset (-5, 0) plus the third of a pixel.
    let far = shifts(shadow(10.0, 0.0, 5.0, gaussian(), true));
    assert_eq!(far.0, vec![[-5.0 + aa, aa, 0.0, 0.0]], "Distance 5 carries the light offset plus the sub-pixel offset");
    // The gate: other contours, the identity blur and a Spread that dilates keep today's program.
    for (s, what) in [
        (shadow(10.0, 0.0, 0.0, Contour::Linear, true), "a Linear contour"),
        (shadow(1.0, 0.0, 0.0, gaussian(), true), "Size 1"),
        (shadow(2.0, 0.5, 0.0, gaussian(), true), "Size 2 Spread 50 %"),
        (shadow(10.0, 0.5, 5.0, gaussian(), true), "Size 10 Spread 50 % at Distance 5"),
    ] {
        let mut flag_off = s.clone();
        flag_off.anti_alias = false;
        assert_eq!(shifts(s), shifts(flag_off), "the {what} drop shadow program moved with Anti-aliased");
    }
}

/// #14934 review: the GPU's gate is the CPU's rule, including its two degenerate neighbours. At
/// Size 1, and at Size 2 with Choke 50 %, the blur the map gets has width 1, which is the
/// identity, so a sub-pixel source offset would be the entire map; at any Choke that dilates the
/// CPU recomputes its distance field on the offset map while this builder shifts a whole-pixel
/// field of the unshifted shape. In every one of those the program must be the Anti-aliased-off
/// program, stage for stage and key for key. Away from the degeneracies the offset follows the
/// inputs, not the measured Size 10.
#[test]
fn anti_aliased_inner_shadow_stage_follows_the_measured_geometry() {
    use photocraft_doc::{Contour, FxCommon, Shadow};
    let pts: [(f32, f32); 11] = [
        (0.0, 0.0),
        (0.117, 0.023),
        (0.172, 0.055),
        (0.234, 0.117),
        (0.305, 0.234),
        (0.383, 0.414),
        (0.523, 0.688),
        (0.617, 0.812),
        (0.703, 0.891),
        (0.805, 0.953),
        (1.0, 1.0),
    ];
    let gaussian = || Contour::Custom {
        name: "Gaussian".into(),
        points: pts.iter().map(|(input, output)| photocraft_doc::adjust::CurvePoint { input: *input, output: *output }).collect(),
        corners: (0..pts.len()).map(|i| i > 0 && i < pts.len() - 1).collect(),
    };
    let shadow = |size: f32, spread: f32, distance: f32, anti_aliased: bool| Shadow {
        common: FxCommon::new(BlendMode::Normal, 1.0),
        color: photocraft_color::Color::BLACK,
        angle: 0.0,
        use_global_light: false,
        distance,
        spread,
        size,
        contour: gaussian(),
        anti_alias: anti_aliased,
        noise: 0.0,
        knocks_out: false,
    };
    // The inner branch always builds its source shift stage (it is where `1 - alpha` happens); a
    // Choke that dilates at a Distance other than 0 adds a second one for the distance field.
    let shift_key = |e: &Effect| -> (Vec<[f32; 4]>, u64) {
        let p = program(e, &GlobalLight::default(), false);
        (p.stages.iter().filter(|s| s.kernel == Kernel::MShift).map(|s| s.p0).collect(), p.key)
    };
    let source_shift = |e: &Effect| -> [f32; 4] {
        let (stages, _) = shift_key(e);
        assert!(!stages.is_empty(), "the inner branch builds its source shift stage for {e:?}");
        stages[0]
    };
    for (size, spread, what) in [
        (1.0, 0.0, "Size 1 (blur width 1: the identity)"),
        (2.0, 0.5, "Size 2 Choke 50 % (blur width 1)"),
        (10.0, 0.5, "Size 10 Choke 50 % (the CPU dilates an offset map, the GPU a whole-pixel field)"),
        (10.0, 0.05, "Size 10 Choke 5 % (dilates 1 px too)"),
    ] {
        let on = shift_key(&Effect::InnerShadow(shadow(size, spread, 0.0, true)));
        let off = shift_key(&Effect::InnerShadow(shadow(size, spread, 0.0, false)));
        assert_eq!(on, off, "the {what} inner shadow program moved with Anti-aliased: on {:?}, off {:?}", on.0, off.0);
    }
    // Away from the degeneracies the rule is in the inputs: Size 1.5 and Size 20 take the offset
    // exactly as the measured Size 10 does, and so does a Choke that dilates nothing.
    let aa = -1.0f32 / 3.0;
    for size in [1.5, 2.0, 3.0, 20.0] {
        let p0 = source_shift(&Effect::InnerShadow(shadow(size, 0.0, 0.0, true)));
        assert_eq!(p0, [aa, aa, 1.0, 1.0], "Size {size} at Choke 0 must carry the CPU's sub-pixel offset");
    }
    let thin = shift_key(&Effect::InnerShadow(shadow(10.0, 0.04, 0.0, true)));
    assert_eq!(thin.0, vec![[aa, aa, 1.0, 1.0]], "Choke 4 % dilates nothing (round(0.4) = 0), so the map shape is the measured one");
    let thin_off = shift_key(&Effect::InnerShadow(shadow(10.0, 0.04, 0.0, false)));
    assert_ne!(thin.1, thin_off.1, "and the flag still invalidates that program's key");
    // The gate reads the Size and Choke, not the measured Distance 0: at Distance 5 (angle 0, so a
    // whole-pixel light offset of -5, 0) the Choke 0 program carries that offset plus the third of
    // a pixel, exactly as `shadow_map` shifts by `dx + aa`; the Choke 50 % program at the same
    // Distance stays whole-pixel, gated like every other dilating Choke, and keeps its second
    // (distance field) shift stage exactly as it does with the flag off.
    let far_on = source_shift(&Effect::InnerShadow(shadow(10.0, 0.0, 5.0, true)));
    assert_eq!(far_on, [-5.0 + aa, 0.0 + aa, 1.0, 1.0], "Size 10 Choke 0 at Distance 5 must carry the light offset plus the sub-pixel offset");
    let far_off = source_shift(&Effect::InnerShadow(shadow(10.0, 0.0, 5.0, false)));
    assert_eq!(far_off, [-5.0, 0.0, 1.0, 1.0], "with the flag off the shift stays the whole-pixel light offset");
    let far_on_key = shift_key(&Effect::InnerShadow(shadow(10.0, 0.0, 5.0, true))).1;
    assert_ne!(far_on_key, shift_key(&Effect::InnerShadow(shadow(10.0, 0.0, 5.0, false))).1, "and the flag invalidates the Distance 5 program key");
    let far_choke_on = shift_key(&Effect::InnerShadow(shadow(10.0, 0.5, 5.0, true)));
    let far_choke_off = shift_key(&Effect::InnerShadow(shadow(10.0, 0.5, 5.0, false)));
    assert_eq!(far_choke_on.0.len(), 2, "Choke 50 % at Distance 5 shifts the source and the distance field");
    assert_eq!(far_choke_on, far_choke_off, "the Choke 50 % program at Distance 5 stayed whole-pixel: on {:?}, off {:?}", far_choke_on.0, far_choke_off.0);
}

/// #14984: the GPU's Satin program takes the CPU's Anti-aliased sub-pixel offset on both of its
/// shifted copies (`satin_aa_shift`), so the pattern moves while the Distance stays. Linear,
/// unmeasured contours and Size 1 keep today's program, key and all.
#[test]
fn anti_aliased_satin_shifts_both_copies() {
    use photocraft_doc::{Contour, Satin};
    let named = |name: &str| Contour::Custom {
        name: name.into(),
        points: [(0.0, 0.0), (0.383, 0.414), (1.0, 1.0)]
            .iter()
            .map(|(input, output)| photocraft_doc::adjust::CurvePoint { input: *input, output: *output })
            .collect(),
        corners: vec![false, true, false],
    };
    let satin = |size: f32, contour: Contour, anti_aliased: bool| Satin {
        common: FxCommon::new(BlendMode::Normal, 1.0),
        color: photocraft_color::Color::BLACK,
        angle: 90.0,
        distance: 20.0,
        size,
        contour,
        anti_alias: anti_aliased,
        invert: false,
    };
    let shifts = |s: Satin| -> (Vec<[f32; 4]>, u64) {
        let p = program(&Effect::Satin(s), &GlobalLight::default(), false);
        (p.stages.iter().filter(|s| s.kernel == Kernel::MShift).map(|s| s.p0).collect(), p.key)
    };
    let aa = photocraft_compose::effects::satin_aa_shift(true, &named("Gaussian"), 10.0);
    assert_eq!(aa, -1.0 / 3.0, "the CPU offset the GPU has to copy");
    // Angle 90, Distance 20: the copies sit at (0, ±20) (`offset` rounds; -0.0 for the x of the first).
    let off = shifts(satin(10.0, named("Gaussian"), false));
    assert_eq!(off.0.len(), 2, "a Satin shifts the shape twice");
    for name in ["Gaussian", "Ring"] {
        let on = shifts(satin(10.0, named(name), true));
        assert_eq!(on.0.len(), 2, "{name}: still two shifts");
        for (o, f) in on.0.iter().zip(&off.0) {
            assert_eq!([o[0], o[1], o[2], o[3]], [f[0] + aa, f[1] + aa, f[2], f[3]], "{name}: each copy carries the sub-pixel offset");
        }
        assert_ne!(on.1, off.1, "{name}: the flag has to invalidate the cached program");
    }
    for (s, what) in
        [(satin(10.0, Contour::Linear, true), "Linear"), (satin(10.0, named("Cone"), true), "Cone"), (satin(1.0, named("Gaussian"), true), "Size 1")]
    {
        let mut flag_off = s.clone();
        flag_off.anti_alias = false;
        assert_eq!(shifts(s), shifts(flag_off), "the {what} Satin program moved with Anti-aliased");
    }
}

// ---- whole-window Smooth Emboss transition (GPU counterpart) -------------------------------

/// The synthetic RGB8 recipe: Smooth Emboss, local 45° light, Linear gloss, no contour or
/// texture, own integer geometry. No fixture, no third-party asset.
fn emboss(size: f32, soften: f32, altitude: f32, depth: f32) -> Bevel {
    Bevel {
        enabled: true,
        style: photocraft_doc::BevelStyle::Emboss,
        technique: photocraft_doc::BevelTechnique::Smooth,
        depth,
        up: false,
        size,
        soften,
        angle: 45.0,
        altitude,
        use_global_light: false,
        gloss_contour: Contour::Linear,
        gloss_anti_alias: false,
        highlight: FxCommon::new(BlendMode::Screen, 0.75),
        highlight_color: photocraft_color::Color::WHITE,
        shadow: FxCommon::new(BlendMode::Multiply, 0.75),
        shadow_color: photocraft_color::Color::BLACK,
        contour: None,
        texture: None,
    }
}

fn transition(b: &Bevel, light: &GlobalLight, rgb8: bool) -> f32 {
    super::builders::smooth_emboss_transition(b, &photocraft_compose::effects::bevel_geom(b), light, rgb8)
}

/// The old 45° path and the 60° / 90° transition, including the real byte flag and the
/// finite-window reach gate; the weight is continuous and its ends are exact.
#[test]
fn smooth_emboss_transition_gates_and_ends() {
    let light = GlobalLight::default();
    let base = emboss(12.0, 2.0, 52.0, 2.0);
    let t = transition(&base, &light, true);
    assert!(t > 0.0 && t < 1.0, "52° is inside the transition: {t}");
    assert_eq!(transition(&emboss(12.0, 2.0, 45.0, 2.0), &light, true), 0.0, "45° and below keep the old path");
    assert_eq!(transition(&emboss(12.0, 2.0, 30.0, 2.0), &light, true), 0.0);
    assert_eq!(transition(&emboss(12.0, 2.0, 90.0, 2.0), &light, true), 1.0, "90° takes the whole window");
    assert_eq!(transition(&emboss(12.0, 2.0, 0.0, 2.0), &light, true), 0.0, "0° keeps the old path");
    // The CPU's f32 gate, in the CPU's order, for the same shape and light.
    let g = photocraft_compose::effects::bevel_geom(&base);
    assert_eq!(transition(&emboss(12.0, 2.0, 60.0, 2.0), &light, true), 1.0, "60° is already the whole window at depth 200 %");
    let m: f32 = base.depth.abs() * (1.0 - 1.0 / (2.0 * g.width));
    let cot = 1.0 / base.altitude.to_radians().tan();
    let cot_c = m / ((1.0 + m * m).sqrt() + 1.0);
    let u = ((1.0 - cot) / (1.0 - cot_c)).clamp(0.0, 1.0);
    assert_eq!(t, u * u * (3.0 - 2.0 * u), "same weight as the CPU's whole_window_blend");
    // No real RGB8 context, illegal altitude/depth, or a window too small for the summed
    // radii all keep the original algorithm.
    assert_eq!(transition(&base, &light, false), 0.0);
    assert_eq!(transition(&emboss(12.0, 2.0, 90.001, 2.0), &light, true), 0.0);
    assert_eq!(transition(&emboss(12.0, 2.0, 60.0, 0.0), &light, true), 0.0);
    assert_eq!(transition(&emboss(12.0, 10.0, 60.0, 2.0), &light, true), 0.0, "the reach sum exceeds size + soften + 2");
    // Global and local altitude route through the same gate; the azimuth does not move it.
    let mut global = emboss(12.0, 2.0, 20.0, 2.0);
    global.use_global_light = true;
    let l = GlobalLight { angle: 120.0, altitude: 52.0 };
    assert_eq!(transition(&global, &l, true), t);
    for angle in [0.0, 45.0, 90.0, 180.0, 270.0] {
        assert_eq!(transition(&emboss(12.0, 2.0, 52.0, 2.0), &GlobalLight { angle, ..light }, true), t, "azimuth {angle}");
    }
    // Non-target styles and option combinations keep the original path. Odd, fractional
    // and small widths are now eligible for lighting (A's clip gate is separate), so those
    // old exclusion cases are no longer asserted here.
    for b in [
        Bevel { style: photocraft_doc::BevelStyle::PillowEmboss, ..base.clone() },
        Bevel { style: photocraft_doc::BevelStyle::StrokeEmboss, ..base.clone() },
        Bevel { gloss_anti_alias: true, ..base.clone() },
        Bevel { contour: Some(photocraft_doc::BevelContour { contour: Contour::Linear, range: 0.5, anti_alias: false }), ..base.clone() },
        Bevel {
            texture: Some(photocraft_doc::BevelTexture {
                id: Default::default(),
                name: "t".into(),
                depth: 1.0,
                invert: false,
                link: false,
                phase: (0.0, 0.0),
                scale: 1.0,
            }),
            ..base.clone()
        },
    ] {
        assert_eq!(transition(&b, &light, true), 0.0, "not in the lighting domain: {b:?}");
    }
    // Small widths fade out over one pixel of x; size 4 -> 4.001 cannot activate the
    // lighting abruptly, and odd/fractional widths interpolate continuously.
    assert_eq!(transition(&emboss(4.0, 0.0, 90.0, 2.0), &light, true), 0.0, "size 4 has x = 2");
    let small = transition(&emboss(4.001, 0.0, 90.0, 2.0), &light, true);
    assert!((0.0..1e-4).contains(&small), "size 4.001 activates only by smoothstep: {small}");
    let odd = transition(&emboss(9.0, 2.0, 52.0, 2.0), &light, true);
    assert!(odd > 0.0 && odd < 1.0, "odd width is inside the continuous transition: {odd}");
}

/// One composite LUT stands for C_w then C_s on a row, at any interior t.
#[test]
fn smooth_emboss_prefilter_is_one_row_kernel() {
    let (w, s, t) = (6i32, 2.0, 0.4);
    let (r, k) = super::builders::smooth_emboss_prefilter(w, s, t);
    let (rw, cw) = photocraft_compose::effects::tent_kernel(w as f32);
    let (rs, cs) = photocraft_compose::effects::tent_kernel(s);
    assert_eq!(r, rw + rs);
    assert_eq!(k.len() as i32, 2 * r + 1);
    let line: Vec<f32> = (0..97).map(|x| if x % 11 == 3 || (30..60).contains(&x) { 1.0 } else { 0.0 }).collect();
    let at = |v: &[f32], i: i64| if i >= 0 && i < v.len() as i64 { v[i as usize] } else { 0.0 };
    // A finite window truncates the C_w intermediate: a direct C_w then C_s at x = 0 sees
    // no C_w values left of the window, while a composite kernel is equivalent to padding
    // that intermediate by r_s more zeros. Keep the counter-example; only output points
    // whose full read domain fits inside the window (or whose halo is padded) may be equal.
    let halo = r as i64 + 1 + 1; // r_s + shading gradient + post-lighting tent radius in the real program
    // `pad` is the zero halo of the C_w intermediate, on both sides of the source window.
    let two_pass = |x: i64, pad: i32| {
        let mut mid = vec![0.0f32; line.len() + 2 * pad as usize];
        for q in 0..mid.len() as i64 {
            let c = q - pad as i64; // centre in source coordinates
            for (i, &a) in cw.iter().enumerate() {
                mid[q as usize] += at(&line, c + i as i64 - rw as i64) * a;
            }
        }
        let mid_at = |i: i64| if i >= 0 && i < mid.len() as i64 { mid[i as usize] } else { 0.0 };
        let mut old = 0.0f32;
        for (i, &b) in cs.iter().enumerate() {
            old += mid_at(x + pad as i64 + i as i64 - rs as i64) * b;
        }
        old
    };
    let whole = |x: i64| {
        let mut v = 0.0f32;
        for i in -w..=w {
            v += at(&line, x + i as i64) * if i.abs() < w { (w - i.abs()) as f32 / (w * w) as f32 } else { 0.0 };
        }
        v
    };
    let composite = |x: i64| {
        let mut v = 0.0f32;
        for (i, &a) in k.iter().enumerate() {
            v += at(&line, x + i as i64 - (rw + rs) as i64) * a;
        }
        v
    };
    assert!((composite(0) - ((1.0 - t) * two_pass(0, 0) + t * whole(0))).abs() > 1e-3, "the truncated C_w intermediate is a real counter-example");
    for x in halo..line.len() as i64 - halo {
        assert!((composite(x) - ((1.0 - t) * two_pass(x, halo as i32) + t * whole(x))).abs() < 1e-5, "x {x}: padded halo makes the row kernels equal");
    }
    assert!((k.iter().sum::<f32>() - 1.0).abs() < 1e-5, "both kernels are normalised");
    let (r1, k1) = super::builders::smooth_emboss_prefilter(w, 0.0, 1.0);
    assert_eq!(r1, w, "the composite LUT keeps C_w's own radius");
    for (i, &v) in k1.iter().enumerate() {
        let d = (i as i32 - w).abs();
        assert!((v - if d < w { (w - d) as f32 / (w * w) as f32 } else { 0.0 }).abs() < 1e-6, "tap {i}");
    }
}

/// The 30° (old), 52° (middle) and 60° / 90° (whole-window) programs: same maps, distinct
/// keys, and only the target domain takes the new stages.
#[test]
fn smooth_emboss_programs_take_the_transition_in_steps() {
    let light = GlobalLight { angle: 120.0, altitude: 30.0 };
    let make = |altitude: f32, depth: f32, size: f32, soften: f32, style: photocraft_doc::BevelStyle| {
        let mut b = emboss(size, soften, altitude, depth);
        b.style = style;
        b.use_global_light = true;
        Effect::BevelEmboss(b)
    };
    let mut mid_light = light;
    mid_light.altitude = 52.0;
    let old = program_with(&make(30.0, 2.0, 12.0, 2.0, photocraft_doc::BevelStyle::Emboss), &light, StrokeShape::Raster, &[], (0.0, 0.0), true);
    let mid = program_with(&make(30.0, 2.0, 12.0, 2.0, photocraft_doc::BevelStyle::Emboss), &mid_light, StrokeShape::Raster, &[], (0.0, 0.0), true);
    let full = program_with(
        &make(30.0, 2.0, 12.0, 2.0, photocraft_doc::BevelStyle::Emboss),
        &GlobalLight { altitude: 90.0, ..light },
        StrokeShape::Raster,
        &[],
        (0.0, 0.0),
        true,
    );
    let plain = program_with(
        &make(30.0, 2.0, 12.0, 2.0, photocraft_doc::BevelStyle::Emboss),
        &GlobalLight { altitude: 90.0, ..light },
        StrokeShape::Raster,
        &[],
        (0.0, 0.0),
        false,
    );
    for p in [&old, &mid, &full, &plain] {
        assert_eq!(p.maps, 2);
        assert_eq!(p.stages.iter().filter(|s| s.out.is_some()).count(), 2);
        assert!(p.stages.last().unwrap().out == Some(1));
    }
    assert_ne!(old.key, mid.key);
    assert_ne!(mid.key, full.key);
    // Colours and opacities are not part of a program's identity.
    let mut painted = emboss(12.0, 2.0, 30.0, 2.0);
    painted.use_global_light = true;
    painted.highlight_color = photocraft_color::Color::rgb(0.9, 0.1, 0.2);
    assert_eq!(program_with(&Effect::BevelEmboss(painted), &mid_light, StrokeShape::Raster, &[], (0.0, 0.0), true).key, mid.key);
    // At 30° no signed field or final split is built; the original shading remains.
    assert!(!old.stages.iter().any(|s| s.kernel == Kernel::MBevelShade && s.p1[3] < 0.0), "the old path has no field generator");
    assert!(!old.stages.iter().any(|s| s.kernel == Kernel::MBevelShade && s.p1[3] > 1.5), "the old path has no split stage");
    // Non-RGB8 keeps the legacy program whatever the altitude.
    assert_eq!(
        plain.key,
        program_with(
            &make(30.0, 2.0, 12.0, 2.0, photocraft_doc::BevelStyle::Emboss),
            &GlobalLight { altitude: 90.0, ..light },
            StrokeShape::Raster,
            &[],
            (0.0, 0.0),
            false
        )
        .key
    );
    // A non-target style takes the old program at any altitude.
    let other = program_with(
        &make(30.0, 2.0, 12.0, 2.0, photocraft_doc::BevelStyle::PillowEmboss),
        &GlobalLight { altitude: 90.0, ..light },
        StrokeShape::Raster,
        &[],
        (0.0, 0.0),
        true,
    );
    assert_ne!(full.key, other.key);

    assert_eq!(mid.stages.len(), 9, "two height axes, support column and row, one signed field, its two blur axes and two final colours");
    let (_, n) = mid.temps();
    assert!(n <= 3, "{n} MAP32 temporaries for {} stages", mid.stages.len());
    assert_eq!(n, 3, "the field, support and height overlap in three slots");
    // Every stage is a known kernel, with a LUT only where a convolution needs one.
    assert!(mid.stages.iter().all(|s| matches!(s.kernel, Kernel::MBlur | Kernel::MBevelH | Kernel::MBevelShade)));
    assert_eq!(mid.stages.iter().filter(|s| s.kernel == Kernel::MBevelShade && s.p1[3] < 0.0).count(), 1, "one signed-field generator");
    assert_eq!(mid.stages.iter().filter(|s| s.kernel == Kernel::MBlur).count(), 4, "two height axes and two lighting blur axes");
    assert_eq!(mid.stages.iter().filter(|s| s.kernel == Kernel::MBevelShade && s.p1[3] > 1.5).count(), 2, "both colours split the same field");
    let split: Vec<_> = mid.stages.iter().filter(|s| s.kernel == Kernel::MBevelShade && s.p1[3] > 1.5).collect();
    assert_eq!(split[0].a, split[1].a, "one blurred signed field for both colours");
    assert_eq!(split[0].b, split[1].b, "one binary support for both colours");
    assert!(split.iter().all(|s| s.s == Some(In::Shape)), "the shape supplies the inner region");
    // t=1 builds no interpolated LUT: its height LUT is the whole-window tent itself.
    let (r, _) = super::builders::smooth_emboss_prefilter(6, 2.0, 1.0);
    let height_lut = full.stages.iter().find(|s| s.kernel == Kernel::MBlur).and_then(|s| s.lut.as_ref()).unwrap();
    assert_eq!(r, 8, "the interpolated LUT at t=1 would still carry the height-soften radius");
    assert_eq!(height_lut.len(), 2 * 5 + 1, "the program takes the direct whole-window taps (w - 1)");
    assert!(
        height_lut.iter().enumerate().all(|(i, a)| {
            let d = (i as i32 - 5).abs();
            (a - (6 - d) as f32 / 36.0).abs() < 1e-6
        }),
        "t=1 does not build or use the interpolated C_w * C_s LUT"
    );
}

/// Windows, apron and partial refresh: the same program over a shape damage and over a page
/// boundary; the support's B input must not inflate the earlier stages' windows.
#[test]
fn smooth_emboss_windows_and_partial_refresh() {
    let mut light = GlobalLight { angle: 120.0, altitude: 30.0 };
    light.altitude = 60.0;
    let mut b = emboss(12.0, 2.0, 60.0, 2.0);
    b.use_global_light = false;
    let p = program_with(&Effect::BevelEmboss(b), &light, StrokeShape::Raster, &[], (0.0, 0.0), true);
    let region = Rect::new(0, 0, 640, 96);
    let full = p.windows(region, region, &|_| 0);
    let d = Rect::new(300, 30, 316, 46); // a local edit across a page boundary
    let part = p.windows(d, region, &|_| 0);
    assert!(full.iter().all(|w| !w.is_empty()));
    assert!(part.iter().all(|w| !w.is_empty()), "every pass in the chain is needed for the edit");
    assert!(part.iter().zip(&full).all(|(a, b)| a.width() <= b.width() && a.height() <= b.height()), "an edit recomputes no more than a full refresh");
    let reach = p.reach(&|_| 0);
    let last = *part.last().unwrap();
    assert!(last.contains_rect(&d.inflate(reach).intersect(&region)), "final map covers the damage grown by the program reach");
    for (i, s) in p.stages.iter().enumerate() {
        for inp in [s.a, s.b, s.s].into_iter().flatten() {
            if let In::Val(k) = inp {
                let r = MapProgram::input_radius(s, inp);
                assert!(part[k].contains_rect(&part[i].inflate(r).intersect(&region)), "stage {i} reads {inp:?} at radius {r}");
            }
        }
    }
    // The horizontal support reads A at r and B at ±1; growing B by r would widen the
    // height stages' page apron without any shader read there. p1.z is the
    // horizontal-pass flag, p1.y the A flag.
    let sup = p.stages.iter().position(|s| s.kernel == Kernel::MBevelH && s.p1[2] > 0.5).unwrap();
    let b_in = p.stages[sup].b.unwrap();
    assert_eq!(MapProgram::input_radius(&p.stages[sup], b_in), 1);
    assert_eq!(MapProgram::input_radius(&p.stages[sup], p.stages[sup].a.unwrap()), p.stages[sup].radius);
    assert_eq!(p.stages[sup].radius, photocraft_compose::effects::bevel_geom(&emboss(12.0, 2.0, 60.0, 2.0)).width as i32 - 1);
    // A width / soften that fails the finite-window reach keeps the original program.
    let big = program_with(&Effect::BevelEmboss(emboss(12.0, 10.0, 60.0, 2.0)), &light, StrokeShape::Raster, &[], (0.0, 0.0), true);
    let excluded =
        program_with(&Effect::BevelEmboss(emboss(12.0, 10.0, 60.0, 2.0)), &GlobalLight { altitude: 30.0, ..light }, StrokeShape::Raster, &[], (0.0, 0.0), true);
    assert_eq!(big.key, excluded.key);
    assert!(!excluded.stages.iter().any(|s| s.kernel == Kernel::MBevelShade && s.p1[3] < 0.0), "exclusion keeps the original shade pass");
    assert!(!excluded.stages.iter().any(|s| s.kernel == Kernel::MBevelShade && s.p1[3] > 1.5), "exclusion keeps the original split");
    // The excluded program's height LUT is the old tent, not the interpolated one.
    let old_tent = photocraft_compose::effects::tent_kernel(6.0).1;
    let excluded_lut = excluded.stages.iter().find(|s| s.kernel == Kernel::MBlur).and_then(|s| s.lut.as_ref()).unwrap();
    assert!(excluded_lut.iter().zip(&old_tent).all(|(a, b)| (a - b).abs() < 1e-6), "the original height weights remain");
    // Global light and local light take the same effective altitude into the gate: the
    // program's t and p0/p1 coefficients are identical when the effective altitude matches.
    let mut local = emboss(12.0, 2.0, 52.0, 2.0);
    local.use_global_light = false;
    let mut global = local.clone();
    global.use_global_light = true;
    let l = GlobalLight { angle: 120.0, altitude: 52.0 };
    let gp = program_with(&Effect::BevelEmboss(global), &l, StrokeShape::Raster, &[], (0.0, 0.0), true);
    let lp = program_with(&Effect::BevelEmboss(local), &GlobalLight { altitude: 20.0, ..light }, StrokeShape::Raster, &[], (0.0, 0.0), true);
    assert_ne!(gp.key, lp.key, "the light vector follows its own angle");
    let luts: Vec<_> = gp.stages.iter().filter_map(|s| s.lut.clone()).collect();
    let lp_luts: Vec<_> = lp.stages.iter().filter_map(|s| s.lut.clone()).collect();
    assert_eq!(luts, lp_luts, "the same effective altitude gives the same t and LUT weights");
    assert_eq!(gp.stages.len(), lp.stages.len());
    // Under the continuous gate a zero soften still lights: height axes, packed
    // support, one signed field (no post-lighting axes at soften' = 1), two colours.
    let no_soft = program_with(&Effect::BevelEmboss(emboss(12.0, 0.0, 60.0, 2.0)), &light, StrokeShape::Raster, &[], (0.0, 0.0), true);
    assert_eq!(no_soft.stages.len(), 7, "height axes, support column and row, one signed field, two colours");
    assert_eq!(no_soft.stages.iter().filter(|s| s.kernel == Kernel::MBevelShade && s.p1[3] < 0.0).count(), 1);
    let (_, n) = no_soft.temps();
    assert_eq!(n, 3, "the second support still holds the height, column and its output");
}

// ---- round-8 candidate behaviour tests (throwaway projection only) --------------------------

/// A's clip eligibility stays on the original integer/even-width shape, while the lighting
/// gate is continuous: odd and fractional widths can activate lighting with A off.
#[test]
fn candidate_lighting_and_clip_gates_are_separate() {
    let light = GlobalLight::default();
    let clip = |size: f32, soften: f32| {
        super::builders::rgb8_transition_shape(&emboss(size, soften, 60.0, 2.0), &photocraft_compose::effects::bevel_geom(&emboss(size, soften, 60.0, 2.0)))
    };
    assert!(clip(12.0, 2.0), "the original even/integer shape keeps A's clip");
    assert!(!clip(9.0, 2.0), "odd width has no A clip");
    assert!(!clip(12.5, 2.0), "fractional size has no A clip");
    assert!(!clip(12.0, 2.5), "fractional soften has no A clip");
    assert!(transition(&emboss(9.0, 2.0, 52.0, 2.0), &light, true) > 0.0, "lighting does not require A");
    assert_eq!(transition(&emboss(9.0, 2.0, 52.0, 2.0), &light, false), 0.0, "lighting still needs a real RGB8 context");
}

/// The single-radius support chain holds B_w and on_bevel in one column and one row pass;
/// the final split reads the centre signed field and applies A once or the smooth decay.
#[test]
fn candidate_single_support_and_final_split_parameters() {
    let light = GlobalLight { angle: 120.0, altitude: 90.0 };
    let mut b = emboss(12.0, 2.0, 30.0, 2.0);
    b.use_global_light = true;
    let p = program_with(&Effect::BevelEmboss(b), &light, StrokeShape::Raster, &[], (0.0, 0.0), true);
    assert_eq!(p.stages.len(), 9);
    let cols: Vec<_> = p.stages.iter().filter(|s| s.kernel == Kernel::MBevelH).collect();
    assert_eq!(cols.len(), 2, "one column and one row support pass");
    assert_eq!(cols[0].p1[2], 0.0, "the column pass writes the support bit without B");
    assert!(cols[1].p1[2] > 0.5, "the row pass is horizontal and flagged");
    assert_eq!(cols[1].b, cols[1].s.or(cols[1].b), "the row has the height in B");
    let splits: Vec<_> = p.stages.iter().filter(|s| s.kernel == Kernel::MBevelShade && s.p1[3] > 1.5).collect();
    assert_eq!(splits.len(), 2);
    assert!(splits.iter().all(|s| s.p3[1] > 0.0 && s.p3[2] > 0.5), "t and the A flag reach the final pass");
    assert_eq!(splits[0].b, splits[1].b, "one packed support for both colours");
    assert_eq!(splits[0].a, splits[1].a, "one signed field for both colours");
    let (_, n) = p.temps();
    assert_eq!(n, 3, "three MAP32 slots");
}

/// The height width is the original bevel_geom stepwise w = ceil(max(size,1)/2):
/// the four pre-registered identical sizes share one w, and the 14.25/15 pair
/// shares the next. The height has ONE T_w with no adjacent-width mixing; the
/// soften keeps its own independent continuous kernel parts (q from real width).
#[test]
fn candidate_effective_width_lut_and_radius() {
    let width = |size: f32| super::builders::effective_height_width(&photocraft_compose::effects::bevel_geom(&emboss(size, 2.0, 60.0, 2.0)));
    let just_above = 12.0 + 1.0 / 1024.0; // exact 12.0009765625, no excessive precision
    for size in [just_above, 12.25, 12.5, 12.75, 13.0] {
        assert_eq!(width(size), 7.0, "same-height family at size {size}");
    }
    assert_eq!(width(14.25), 8.0);
    assert_eq!(width(15.0), 8.0);
    assert_ne!(width(14.25), width(13.0), "the two measured families differ");
    // Fractional soften still has its own continuous parts, unused by the height.
    let (ns, ns1, qs) = super::builders::effective_width_parts(2.5);
    assert_eq!((ns, ns1), (2, 3));
    assert!(qs > 0.0 && qs < 1.0, "soften q normalises two tents: {qs}");
    let (r, k) = super::builders::smooth_emboss_prefilter(6, 2.0, 0.5);
    let (r0, k0) = super::builders::smooth_emboss_prefilter(6, 2.0, 0.25);
    assert_eq!(r, r0, "a single integer width fixes the radius");
    assert_eq!(k.len(), k0.len());
    assert!((k.iter().sum::<f32>() - 1.0).abs() < 1e-5, "the composite LUT stays normalised");
    assert!(k.iter().zip(&k0).any(|(a, b)| (a - b).abs() > 1e-6), "t changes the taps");
}

/// Fractional soften and a positive q keep the normal scale and the post-lighting blur in
/// the ordinary float-LUT MBlur path, with the same reach chain and partial windows.
#[test]
fn candidate_fractional_soften_reach_and_windows() {
    let light = GlobalLight { angle: 120.0, altitude: 90.0 };
    let mut b = Bevel { soften: 2.5, ..emboss(12.5, 2.0, 30.0, 2.0) };
    b.use_global_light = true;
    let p = program_with(&Effect::BevelEmboss(b), &light, StrokeShape::Raster, &[], (0.0, 0.0), true);
    assert_eq!(p.stages.len(), 9);
    let blurs: Vec<_> = p.stages.iter().filter(|s| s.kernel == Kernel::MBlur).collect();
    assert_eq!(blurs.len(), 4);
    assert!(blurs.iter().all(|s| s.lut.is_some() && s.p0[2] == 0.0), "float LUT, never shadow_tent");
    assert_eq!(blurs[2].radius, blurs[3].radius, "the two post-lighting axes share a radius");
    let region = Rect::new(0, 0, 640, 96);
    let full = p.windows(region, region, &|_| 0);
    let d = Rect::new(300, 30, 316, 46);
    let part = p.windows(d, region, &|_| 0);
    assert!(part.iter().all(|w| !w.is_empty()));
    assert!(part.iter().zip(&full).all(|(a, b)| a.width() <= b.width() && a.height() <= b.height()));
    let reach = p.reach(&|_| 0);
    assert!(part.last().unwrap().contains_rect(&d.inflate(reach).intersect(&region)));
    for (i, s) in p.stages.iter().enumerate() {
        for inp in [s.a, s.b, s.s].into_iter().flatten() {
            if let In::Val(k) = inp {
                let r = MapProgram::input_radius(s, inp);
                assert!(part[k].contains_rect(&part[i].inflate(r).intersect(&region)), "stage {i} reads {inp:?} at radius {r}");
            }
        }
    }
    let (_, n) = p.temps();
    assert_eq!(n, 3);
}

// ---- round-8 R1/R2 model tests (throwaway projection) -------------------------------------

/// One binary support radius w-1: the B_w coverage bit and the on_bevel bit are
/// independent, so a supported pixel failing the shading gate stays dark and an
/// on_bevel pixel without support stays clipped. A=false uses (1-t)+t*B_w.
#[test]
fn candidate_support_bit_and_on_bevel_are_independent() {
    // emboss(12.5) has the single measured width w=ceil(12.5/2)=7.
    let w: i32 = 7;
    let radius = w - 1;
    // A coverage hit at the last supported position sets B_w; beyond it does not.
    let within = radius;
    let beyond = radius + 1;
    assert!(within.abs() <= radius);
    assert!(beyond.abs() > radius);
    // sup = B_w*1 + on_bevel*2: four reachable combinations.
    let decode = |sup: i32| -> (i32, i32) { (sup & 1, (sup >> 1) & 1) };
    assert_eq!(decode(0), (0, 0));
    assert_eq!(decode(1), (1, 0), "support alone cannot shade");
    assert_eq!(decode(2), (0, 1), "on_bevel alone has no support");
    assert_eq!(decode(3), (1, 1));
    let keep = |t: f32, bw: i32| (1.0 - t) + t * bw as f32;
    assert!((keep(0.5, 1) - 1.0).abs() < 1e-6, "supported exterior keeps the full field");
    assert!((keep(0.5, 0) - 0.5).abs() < 1e-6, "unsupported exterior decays by (1-t)");

    // Both support stages carry the ONE radius in p3.x; no second radius at all.
    let light = GlobalLight { angle: 120.0, altitude: 90.0 };
    let mut b = emboss(12.5, 2.0, 30.0, 2.0);
    b.use_global_light = true;
    let p = program_with(&Effect::BevelEmboss(b), &light, StrokeShape::Raster, &[], (0.0, 0.0), true);
    let cols: Vec<_> = p.stages.iter().filter(|s| s.kernel == Kernel::MBevelH).collect();
    assert_eq!(cols.len(), 2);
    assert_eq!(cols[0].p3[0], radius as f32, "one support radius w-1");
    assert_eq!(cols[0].p3[1], 0.0, "no second radius or q in p3");
    assert_eq!(cols[1].p3, cols[0].p3, "both passes use the same radius");
    assert_eq!(cols[1].radius, radius);
    assert_eq!(cols[0].p1[2], 0.0, "column pass");
    assert_eq!(cols[1].p1[2], 1.0, "horizontal pass");
    let (_, slots) = p.temps();
    assert_eq!(slots, 3, "no new stage or slot");
}

/// A=true must decode the coverage support bit, not the on_bevel bit: a packed
/// value of 2 (on_bevel only) has no shape support, so the original clip zeroes the
/// transparent exterior; a nonzero faint shape keeps its inner shading.
#[test]
fn candidate_final_split_decodes_support_and_on_bevel_separately() {
    // Bit layout: B_w=1, on_bevel=2 (only four reachable values).
    let decode = |sup: i32| -> (i32, i32) { (sup & 1, (sup >> 1) & 1) };
    assert_eq!(decode(2), (0, 1), "on_bevel alone carries no coverage support");
    assert_eq!(decode(1), (1, 0), "support alone");
    assert_eq!(decode(3), (1, 1));
    assert_eq!(decode(0), (0, 0));
    let clip_support = |sup: i32| decode(sup).0;
    assert_eq!(clip_support(2), 0);
    assert_eq!(clip_support(1), 1);
    assert_eq!(clip_support(3), 1);
    // A genuinely eligible integer width takes the A=true branch (p3.z flag).
    let light = GlobalLight { angle: 120.0, altitude: 90.0 };
    let mut b = emboss(12.0, 2.0, 30.0, 2.0);
    b.use_global_light = true;
    let p = program_with(&Effect::BevelEmboss(b), &light, StrokeShape::Raster, &[], (0.0, 0.0), true);
    let splits: Vec<_> = p.stages.iter().filter(|s| s.kernel == Kernel::MBevelShade && s.p1[3] > 1.5).collect();
    assert_eq!(splits.len(), 2);
    assert!(splits.iter().all(|s| s.p3[2] > 0.5), "A flag reaches the final split");
    // A off at the same altitude: the same program shape but no A flag.
    let mut fractional = emboss(12.001, 2.0, 30.0, 2.0);
    fractional.use_global_light = true;
    let pf = program_with(&Effect::BevelEmboss(fractional), &light, StrokeShape::Raster, &[], (0.0, 0.0), true);
    let sf: Vec<_> = pf.stages.iter().filter(|s| s.kernel == Kernel::MBevelShade && s.p1[3] > 1.5).collect();
    assert!(sf.iter().all(|s| s.p3[2] < 0.5), "A off uses the weighted decay");
    assert_eq!(p.stages.len(), pf.stages.len());
    let (_, n) = pf.temps();
    assert_eq!(n, 3);
}

// ---- R3 model negative control (throwaway projection) -------------------------------------

/// The A=true/legacy outer term is the intersection of the on_bevel gate and the
/// binary clip mask. sup=1 (support only) MUST stay dark; sup=2 (on_bevel only)
/// stays clipped; sup=3 shades. Only the attenuation is replaced by the binary
/// mask, never the shading condition itself.
#[test]
fn candidate_clip_support_does_not_replace_the_outer_shading_gate() {
    let decode = |sup: i32| -> (i32, i32) { (sup & 1, (sup >> 1) & 1) };
    let outer = |sup: i32, k: f32| {
        let (bw, on) = decode(sup);
        // A=true / legacy: attenuation is the binary clip mask, on stays on_bevel.
        on as f32 * bw as f32 * k
    };
    let k = 0.37;
    assert_eq!(outer(1, k), 0.0, "support alone cannot light the exterior");
    assert_eq!(outer(2, k), 0.0, "on_bevel without coverage support is clipped");
    assert_eq!(outer(3, k), k, "both gates admit the shading");
    assert_eq!(outer(0, k), 0.0);
    // A=false keeps (1-t)+t*B_w, with on_bevel as the outer envelope.
    let gradient = |sup: i32, t: f32, k: f32| {
        let (bw, on) = decode(sup);
        on as f32 * ((1.0 - t) + t * bw as f32) * k
    };
    assert!((gradient(3, 0.4, k) - k).abs() < 1e-6, "supported exterior gives the full field");
    assert_eq!(gradient(1, 0.4, k), 0.0, "on_bevel gates the support too");
    assert!((gradient(2, 0.4, k) - 0.6 * k).abs() < 1e-6, "on_bevel without support decays by (1-t)");

    // A genuinely eligible integer size reaches the final split with the A flag,
    // A-off fractional does not; neither adds a stage or slot.
    let light = GlobalLight { angle: 120.0, altitude: 90.0 };
    let mut integer = emboss(12.0, 2.0, 30.0, 2.0);
    integer.use_global_light = true;
    let pi = program_with(&Effect::BevelEmboss(integer), &light, StrokeShape::Raster, &[], (0.0, 0.0), true);
    let mut fractional = emboss(12.001, 2.0, 30.0, 2.0);
    fractional.use_global_light = true;
    let pf = program_with(&Effect::BevelEmboss(fractional), &light, StrokeShape::Raster, &[], (0.0, 0.0), true);
    let si: Vec<_> = pi.stages.iter().filter(|s| s.kernel == Kernel::MBevelShade && s.p1[3] > 1.5).collect();
    let sf: Vec<_> = pf.stages.iter().filter(|s| s.kernel == Kernel::MBevelShade && s.p1[3] > 1.5).collect();
    assert!(si.iter().all(|s| s.p3[2] > 0.5) && sf.iter().all(|s| s.p3[2] < 0.5));
    assert_eq!(pi.stages.len(), pf.stages.len());
    let (_, n) = pi.temps();
    assert_eq!(n, 3);
}

/// Model negative control for the column support predicate: the CPU's coverage
/// predicate is nonzero (`bevel_covered`), while `v >= 1.0` is valid only for the
/// horizontal pass reading the packed 0/1 support column. A 0.5 or 1/255 source
/// must count as column coverage; applying v>=1 there loses the real support.
#[test]
fn candidate_column_uses_nonzero_shape_coverage() {
    let bevel_covered = |a: f32| (a.to_bits() & 0x7fff_ffff) != 0;
    for a in [0.5, 1.0 / 255.0, 1.0, -0.0] {
        let want = a != 0.0;
        assert_eq!(bevel_covered(a), want, "coverage {a}");
        if a > 0.0 && a < 1.0 {
            assert!(bevel_covered(a) && a < 1.0, "v>=1 would drop the weak source {a}");
        }
    }
    // Column/horizontal selection is p1[2], not the packed boolean p1.x>0.
    let light = GlobalLight { angle: 120.0, altitude: 90.0 };
    let mut b = emboss(12.5, 2.0, 60.0, 2.0);
    b.use_global_light = false;
    let p = program_with(&Effect::BevelEmboss(b), &light, StrokeShape::Raster, &[], (0.0, 0.0), true);
    let cols: Vec<_> = p.stages.iter().filter(|s| s.kernel == Kernel::MBevelH).collect();
    assert_eq!(cols.len(), 2);
    assert!(cols[0].p1[0] > 0.0 && cols[1].p1[0] > 0.0, "both support passes are packed (t>0)");
    assert_eq!(cols[0].p1[2], 0.0, "column reads In::Shape with bevel_covered");
    assert_eq!(cols[1].p1[2], 1.0, "horizontal reads the packed 0/1 column");
    assert_eq!(cols[0].a, Some(In::Shape));
    assert!(matches!(cols[1].a, Some(In::Val(_))));
    assert_eq!(cols[0].p3[0], cols[1].p3[0], "one radius on both axes");
    let (_, n) = p.temps();
    assert_eq!(n, 3);
}
