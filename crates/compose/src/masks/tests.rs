use super::*;
use photocraft_color::{ColorMode, PixelFormat, SampleType};
use photocraft_doc::LayerMask;
use photocraft_doc::vector::{Knot, Path, Subpath, VectorMask};
use photocraft_rgb8::masks::cache::FORMAT;
use photocraft_rgb8::rectangles::{Rectangles, group_mask_in};
use photocraft_vector::feather::path_area;
use std::sync::Arc;

fn masked_group(path: Path) -> photocraft_doc::Document {
    let mut doc = photocraft_doc::Document::new("edges", photocraft_geom::Size::new(143, 139), ColorMode::Rgb, SampleType::U8);
    let mut paint = Layer::raster("opaque", doc.pixel_format());
    paint.surface_mut().unwrap().fill_rect(doc.bounds(), &[1.0; 4]);
    let mut group = Layer::group("cutout", vec![paint]);
    group.vector_mask = Some(VectorMask::new(path));
    doc.layers.push(group);
    doc
}

#[test]
fn group_mask_rounds_each_axis_before_multiplying_at_corners() {
    // Just below half a pixel on both axes. Both counts reach a half-cell
    // at five fractional bits, whereas rounding directly would round down.
    let phase = 0.5 - 1.0 / 2048.0;
    let (l, t, r, b) = (3.0 + phase, 5.0 + phase, 133.25, 132.75);
    let doc = masked_group(Path::new(vec![Subpath::polygon(&[(r, b), (r, t), (l, t), (l, b)])]));
    let full = crate::flatten(&doc);
    for (x, cols) in [(3, 8), (4, 17), (133, 4), (134, 0)] {
        for (y, rows) in [(5, 7), (6, 15), (132, 11), (133, 0)] {
            assert_eq!(full.get(x, y)[3], (cols * rows) as f32 / 255.0, "at {x},{y}");
        }
    }
    let group = &doc.layers[0];
    let canvas = doc.bounds();
    let alpha: Vec<_> = full.px.iter().map(|p| (p[3] * 255.0).round() as u8).collect();
    let bytes = |surface: Surface| surface.read_region(canvas).iter().map(|v| (v * 255.0).round() as u8).collect::<Vec<_>>();
    let legacy = bytes(combined_mask(group, canvas).unwrap());
    assert_ne!(legacy, alpha);
    let surface = group_mask_in(&doc, group, false, path_area).unwrap();
    let warm = group_mask_in(&doc, group, false, path_area).unwrap();
    assert!(surface.tiles().zip(warm.tiles()).all(|((_, a), (_, b))| Arc::ptr_eq(a, b)));
    assert_eq!(bytes(surface), alpha);
    let rects = Rectangles::new(&group.vector_mask.as_ref().unwrap().path).unwrap();
    assert_eq!(bytes(rects.surface(canvas, 64 * 64 * 12)), alpha);
    assert_eq!(bytes(combined_mask(group, canvas).unwrap()), legacy);
    assert_eq!(crate::render_tiled(&doc, canvas, 13), full);
    let mut bands = Vec::new();
    crate::render_bands(&doc, canvas, 7, |band| {
        bands.extend(band.into_px());
        Ok::<_, ()>(())
    })
    .unwrap();
    assert_eq!(bands, full.px);
    for crop in [Rect::new(3, 5, 4, 119), Rect::new(130, 132, 142, 133), Rect::new(6, 7, 133, 129), Rect::EMPTY] {
        let part = crate::render_layer_in(&doc, group, crop);
        for y in crop.y0..crop.y1 {
            for x in crop.x0..crop.x1 {
                assert_eq!(part.get(x, y), full.get(x, y));
            }
        }
    }
}

#[test]
fn group_mask_uses_document_coordinates_and_rejects_the_whole_ambiguous_path() {
    use photocraft_doc::{FillRule, PathOp};
    use photocraft_geom::Affine;
    let rect = |x, r| Subpath::polygon(&[(x, -2.5), (r, -2.5), (r, 4.75), (x, 4.75)]);
    let path = Path::new(vec![rect(-4.5, 2.25), rect(3.5, 7.75)]);
    let area = Rect::new(-5, -3, 10, 6);
    let values = Rectangles::new(&path).unwrap().render(area);
    assert_eq!(values[0], (8 * 7) as f32 / 255.0);
    assert_eq!(values[8], values[0]);
    let shifted = path.transform(&Affine::translate(32.0, 13.0));
    assert_eq!(Rectangles::new(&shifted).unwrap().render(area.translate(32, 13)), values);
    // Across the rounding threshold these two edited edges differ by a
    // fraction of one f32 ulp at this location.
    let threshold = 8192.0 + (3.5 - 1.0 / 64.0) / 17.0;
    for (delta, count) in [(-1e-8, 3), (1e-8, 4)] {
        let path = Path::new(vec![rect(8190.0, threshold + delta)]);
        let coverage = Rectangles::new(&path).unwrap().render(Rect::new(8192, 0, 8193, 1));
        assert_eq!(coverage, [(count * 15) as f32 / 255.0]);
    }
    let mut doc = masked_group(path);
    let sample = Rect::new(2, 1, 3, 2);
    let mut curved = rect(3.5, 7.75);
    curved.knots[1].in_ctrl.x -= 0.001;
    let mut slanted = rect(3.5, 7.75);
    slanted.knots[1] = Knot::corner(7.75, -2.500_001);
    let mut open = rect(3.5, 7.75);
    open.closed = false;
    let mut cases = vec![curved, slanted, open, rect(1.5, 5.0), rect(2.75, 6.0), rect(5.1, 5.9), rect(5.5, 5.5)];
    cases.extend([PathOp::Join, PathOp::Subtract, PathOp::Intersect, PathOp::Exclude].map(|op| rect(3.5, 7.75).with_op(op)));
    for other in cases {
        doc.layers[0].vector_mask.as_mut().unwrap().path.subpaths[1] = other;
        let group = &doc.layers[0];
        let old = photocraft_vector::vector_mask_values(group.vector_mask.as_ref().unwrap(), sample);
        assert_eq!(crate::render(&doc, sample).px[0][3], old[0]);
        assert!(group_mask_in(&doc, group, false, path_area).is_none());
    }
    for path in [
        Path { fill_rule: FillRule::EvenOdd, ..Path::new(vec![rect(-4.5, 2.25)]) },
        Path { inverted: true, ..Path::new(vec![rect(-4.5, 2.25)]) },
        Path::new(vec![rect(-4.5, f64::INFINITY)]),
        Path::new(vec![rect(f64::NAN, 2.25)]),
        Path::new(vec![rect(-1e30, 2.25)]),
        Path::new((0..100).map(|i| rect(f64::from(i * 4), f64::from(i * 4 + 2))).collect()),
    ] {
        assert!(Rectangles::new(&path).is_none());
    }
}

#[test]
fn group_coverage_does_not_leak_to_other_layers_or_document_formats() {
    let path = Path::new(vec![Subpath::polygon(&[(-1.0, 2.25), (160.0, 2.25), (160.0, 94.0), (-1.0, 94.0)])]);
    let mut doc = masked_group(path);
    let sample = Rect::new(8, 2, 9, 3);
    let group = &doc.layers[0];
    let old = photocraft_vector::vector_mask_values(group.vector_mask.as_ref().unwrap(), sample)[0];
    let patterns = crate::pattern::PreparedPatterns::new(&[], 0);
    let cx = crate::Ctx::for_doc(&doc, &patterns);
    let mut plain = group.children().unwrap()[0].clone();
    plain.vector_mask = group.vector_mask.clone();
    assert_eq!(crate::mask_vals(&plain, sample, &cx).unwrap(), [old]);
    let new = crate::render_tiled_with(&doc, sample, 1, &cx).px[0][3];
    assert_ne!(new, old);
    assert_eq!(crate::render_layer(group, sample).px[0][3], old);
    assert_eq!(crate::mask_vals(&plain, sample, &cx).unwrap(), [old]);
    let changes: &[fn(&mut Layer)] = &[
        |l| l.mask = Some(LayerMask::reveal_all()),
        |l| l.clipped = true,
        |l| l.blend = photocraft_color::BlendMode::Normal,
        |l| l.opacity = 0.8,
        |l| l.fill_opacity = 0.8,
        |l| l.excluded_channels = 1,
        |l| l.advanced.vector_mask_hides_effects = true,
        |l| l.effects.items.push(photocraft_doc::Effect::default_drop_shadow()),
        |l| l.vector_mask.as_mut().unwrap().density = 0.9,
        |l| l.vector_mask.as_mut().unwrap().feather = f32::MIN_POSITIVE,
        |l| l.vector_mask.as_mut().unwrap().enabled = false,
    ];
    for change in changes {
        let mut other = group.clone();
        change(&mut other);
        assert!(group_mask_in(&doc, &other, false, path_area).is_none());
    }
    plain.clipped = true;
    plain.visible = false;
    doc.layers.push(plain);
    assert_eq!(crate::render(&doc, sample).px[0][3], old);
    assert_eq!(crate::render_layer_in(&doc, &doc.layers[0], sample).px[0][3], old);
    doc.layers[1].clipped = false;
    assert_eq!(crate::render_layer_in(&doc, &doc.layers[0], sample).px[0][3], new);
    doc.layers.pop();
    for (mode, depth) in [
        (ColorMode::Rgb, SampleType::U16),
        (ColorMode::Rgb, SampleType::F32),
        (ColorMode::Grayscale, SampleType::U8),
        (ColorMode::Lab, SampleType::U8),
        (ColorMode::Cmyk, SampleType::U8),
    ] {
        (doc.mode, doc.depth) = (mode, depth);
        assert_eq!(crate::render_layer_in(&doc, &doc.layers[0], sample).px[0][3], old);
        assert!(group_mask_in(&doc, &doc.layers[0], false, path_area).is_none());
    }
    // An empty knockout sends CMYK through the two RGB stand-ins without
    // changing alpha. Neither pass has native RGB8 mask coverage.
    let fmt = doc.pixel_format();
    let mut ink = Layer::raster("ink", fmt);
    ink.surface_mut().unwrap().fill_rect(sample, &[0.0, 0.0, 0.0, 1.0, 1.0]);
    doc.layers[0].children_mut().unwrap()[0] = ink;
    let mut knockout = Layer::raster("knockout", fmt);
    knockout.advanced.knockout = photocraft_doc::Knockout::Shallow;
    doc.layers.push(knockout);
    assert!(!crate::cmyk::supports(&doc));
    assert_eq!(crate::cmyk::render_cmyk(&doc, sample).unwrap().px[0][4], old);
}

#[cfg(not(target_arch = "wasm32"))]
#[test]
fn parallel_feathered_pixel_mask_returns_the_same_tiles() {
    let canvas = Rect::new(0, 0, 600, 400);
    let mut layer = Layer::raster("cold shared mask", PixelFormat::RGBA8);
    let mut mask = photocraft_doc::LayerMask::reveal_all();
    mask.surface.fill_rect(canvas, &[0.5]);
    mask.feather = 8.0;
    layer.mask = Some(mask);
    let barrier = std::sync::Barrier::new(8);
    let outputs = std::thread::scope(|scope| {
        let handles: Vec<_> = (0..8)
            .map(|_| {
                let (layer, barrier) = (&layer, &barrier);
                scope.spawn(move || {
                    barrier.wait();
                    combined_mask(layer, canvas).unwrap()
                })
            })
            .collect();
        handles.into_iter().map(|handle| handle.join().unwrap()).collect::<Vec<_>>()
    });
    assert!(outputs.iter().all(|surface| Arc::ptr_eq(surface.tiles().next().unwrap().1, outputs[0].tiles().next().unwrap().1)));
}

/// A feather reaching the canvas edge sees the mask continue past it with its edge values, as
/// in Photoshop (#9475): a rectangle near the edge feathers the same on a taller canvas holding
/// the same mask (clamping each blur pass at the edge brightened it by up to 12 levels at
/// 32 px), and a mask white up to the edge stays white along it.
#[test]
fn feather_at_the_canvas_edge_continues_the_mask_past_it() {
    let mut layer = Layer::raster("edge", PixelFormat::RGBA8);
    let mut mask = photocraft_doc::LayerMask::hide_all();
    mask.surface.fill_rect(Rect::new(40, 20, 120, 60), &[1.0]);
    mask.feather = 32.0;
    layer.mask = Some(mask);
    let canvas = Rect::new(0, 0, 160, 80);
    let tight = combined_mask(&layer, canvas).unwrap().read_region(canvas);
    let tall = combined_mask(&layer, Rect::new(0, -200, 160, 280)).unwrap().read_region(canvas);
    let worst = tight.iter().zip(&tall).map(|(a, b)| (a - b).abs()).fold(0.0_f32, f32::max);
    assert!(worst < 1e-4, "the canvas edge changed the feather by {worst}");

    let mut half = photocraft_doc::LayerMask::hide_all();
    half.surface.fill_rect(Rect::new(0, 0, 80, 80), &[1.0]);
    half.feather = 32.0;
    layer.mask = Some(half);
    let m = combined_mask(&layer, canvas).unwrap().read_region(canvas);
    // Photoshop: every row the same, no darkening towards the top or bottom edge.
    let middle = &m[40 * 160..41 * 160];
    for (y, row) in m.as_chunks::<160>().0.iter().enumerate() {
        assert!(row.iter().zip(middle).all(|(a, b)| (a - b).abs() < 1e-5), "row {y} differs from row 40");
    }
    assert!(middle[0] > 0.99, "the left edge stays white: {}", middle[0]);
}

#[cfg(not(target_arch = "wasm32"))]
#[test]
fn vector_mask_build_inside_a_small_rayon_pool_completes() {
    use rayon::prelude::*;
    use std::sync::mpsc;
    use std::time::Duration;

    let (tx, rx) = mpsc::channel();
    let handle = std::thread::spawn(move || {
        let canvas = Rect::new(0, 0, 512, 512);
        let mut layer = Layer::raster("rayon vector mask", PixelFormat::RGBA8);
        let mut mask = VectorMask::new(photocraft_vector::shapes::ellipse(8.0, 8.0, 496.0, 496.0));
        mask.feather = 8.0;
        layer.vector_mask = Some(mask);
        let pool = rayon::ThreadPoolBuilder::new().num_threads(2).build().unwrap();
        let outputs: Vec<_> = pool.install(|| (0..8).into_par_iter().map(|_| combined_mask(&layer, canvas).unwrap()).collect());
        assert!(outputs.iter().all(|surface| Arc::ptr_eq(surface.tiles().next().unwrap().1, outputs[0].tiles().next().unwrap().1)));
        tx.send(()).unwrap();
    });
    rx.recv_timeout(Duration::from_secs(10)).expect("mask initializer deadlocked inside Rayon");
    handle.join().unwrap();
}

#[test]
fn pixel_edits_refresh_cached_masks_at_every_depth() {
    let canvas = Rect::new(0, 0, 64, 64);
    for sample in [SampleType::U8, SampleType::U16, SampleType::F32] {
        let mut layer = Layer::raster("edited mask", PixelFormat::RGBA8);
        let mut mask = LayerMask::hide_all();
        mask.surface = Surface::new(PixelFormat { sample, ..FORMAT });
        mask.surface.fill_rect(canvas, &[1.0]);
        mask.feather = 4.0;
        layer.mask = Some(mask);

        let first = combined_mask(&layer, canvas).unwrap();
        assert!((first.sample_channel(32, 32, 0) - 1.0).abs() < 1e-6);
        drop(first);
        // No document/undo snapshot shares the input. Previously this write could
        // reuse the original tile address and return the old cached white mask.
        layer.mask.as_mut().unwrap().surface.fill_rect(canvas, &[0.0]);
        let edited = combined_mask(&layer, canvas).unwrap();
        assert_eq!(edited.sample_channel(32, 32, 0), 0.0, "{sample:?}");

        layer.mask.as_mut().unwrap().surface.fill_rect(canvas, &[0.5]);
        let repainted = combined_mask(&layer, canvas).unwrap();
        assert!((repainted.sample_channel(32, 32, 0) - 0.5).abs() < 0.005, "{sample:?}");
        let warm = combined_mask(&layer, canvas).unwrap();
        assert!(repainted.tiles().zip(warm.tiles()).all(|((_, a), (_, b))| Arc::ptr_eq(a, b)));
    }
}

/// #11351: a dab painted into a feathered mask after its combined mask was cached (in place, as a
/// live stroke paints its own copy) gives the same soft result as building it from scratch: the
/// cache is not what showed the stroke hard-edged. The halo is what a redraw must cover
/// ([`pixel_feather_reach`]), and it reaches past the dab.
#[test]
fn a_dab_into_a_cached_feathered_mask_matches_a_fresh_build() {
    let canvas = Rect::new(0, 0, 200, 120);
    let mut layer = Layer::raster("dabbed mask", PixelFormat::RGBA8);
    layer.mask = Some(LayerMask { feather: 10.0, ..LayerMask::reveal_all() });
    let warm = combined_mask(&layer, canvas).unwrap();
    assert!((warm.sample_channel(100, 60, 0) - 1.0).abs() < 1e-6);
    drop(warm);
    let dab = Rect::new(90, 50, 110, 70);
    layer.mask.as_mut().unwrap().surface.fill_rect(dab, &[0.0]);
    let cached = combined_mask(&layer, canvas).unwrap();
    let fresh = build_mask(&layer, canvas);
    assert_eq!(cached.read_region(canvas), fresh.read_region(canvas));
    // Soft across the dab's edge, and changed past it (where the dab's own rect ends).
    let edge = cached.sample_channel(dab.x1, 60, 0);
    assert!(edge > 0.05 && edge < 0.95, "a soft edge at the dab's side: {edge}");
    assert!(cached.sample_channel(dab.x1 + 8, 60, 0) < 0.99, "the feather reaches past the dab");
    let reach = pixel_feather_reach(&layer);
    assert_eq!(reach, photocraft_vector::feather::grow_margin(feather_sigma(10.0)));
    assert!((cached.sample_channel(dab.x1 + reach, 60, 0) - 1.0).abs() < 1e-4, "nothing changes past the reach");
    layer.mask.as_mut().unwrap().feather = 0.0;
    assert_eq!(pixel_feather_reach(&layer), 0);
    layer.mask.as_mut().unwrap().feather = 10.0;
    layer.mask.as_mut().unwrap().enabled = false;
    assert_eq!(pixel_feather_reach(&layer), 0);
}

#[test]
fn matches_the_cpu_mask_and_is_cached() {
    let mut l = Layer::raster("l", PixelFormat::RGBA8);
    let pts = [(5.0, 5.0), (30.0, 6.0), (20.0, 28.0)];
    let knots = pts.iter().map(|&(x, y)| Knot::corner(x, y)).collect();
    let mut path = Path::default();
    path.subpaths.push(Subpath { knots, closed: true, ..Default::default() });
    let mut vm = VectorMask::new(path);
    vm.density = 0.9;
    l.vector_mask = Some(vm);
    let canvas = Rect::new(0, 0, 40, 32);
    let s = combined_mask(&l, canvas).unwrap();
    let want = photocraft_vector::vector_mask_values(l.vector_mask.as_ref().unwrap(), canvas);
    let mut got = Vec::new();
    s.read_region_into(canvas, &mut got);
    for (a, b) in got.iter().zip(&want) {
        assert!((a - b).abs() <= 1.0 / f32::from(u16::MAX));
    }
    let again = combined_mask(&l, canvas).unwrap();
    assert!(s.tiles().zip(again.tiles()).all(|(a, b)| Arc::ptr_eq(a.1, b.1)));
    l.vector_mask = None;
    assert!(combined_mask(&l, canvas).is_none());
}

#[test]
fn hostile_path_coordinates_do_not_overflow() {
    let mut l = Layer::raster("l", PixelFormat::RGBA8);
    let knots = [(-1.0e30, -1.0e30), (1.0e30, 0.0), (0.0, 1.0e30)].iter().map(|&(x, y)| Knot::corner(x, y)).collect();
    let mut path = Path::default();
    path.subpaths.push(Subpath { knots, closed: true, ..Default::default() });
    l.vector_mask = Some(VectorMask::new(path));
    let _ = combined_mask(&l, Rect::new(0, 0, 8, 8));
}

/// A feathered mask whose area is over the working-set budget is built in blocks, not dropped
/// for its default colour (#17060: a mostly black reveal-all mask on a 50 MP canvas showed the
/// layer everywhere). A small budget stands in for the large canvas.
#[test]
fn feathered_mask_over_the_working_budget_keeps_its_shape() {
    let canvas = Rect::new(0, 0, 300, 220);
    let patch = Rect::new(40, 30, 90, 110);
    let mut layer = Layer::raster("over budget", PixelFormat::RGBA8);
    let mut mask = LayerMask::reveal_all();
    mask.surface.fill_rect(canvas, &[0.0]);
    mask.surface.fill_rect(patch, &[1.0]);
    mask.feather = 5.0;
    layer.mask = Some(mask);
    // Room for a 100×100 block of the three f32 planes: the canvas takes several blocks.
    let budget = 100 * 100 * 4 * 3;
    for vector in [false, true] {
        if vector {
            let knots = [(20.0, 20.0), (280.0, 20.0), (280.0, 200.0), (20.0, 200.0)].iter().map(|&(x, y)| Knot::corner(x, y)).collect();
            let mut path = Path::default();
            path.subpaths.push(Subpath { knots, closed: true, ..Default::default() });
            let mut vm = VectorMask::new(path);
            vm.feather = 12.0;
            layer.vector_mask = Some(vm);
        }
        let dense = build_mask_within(&layer, canvas, u64::MAX).read_region(canvas);
        let blocks = build_mask_within(&layer, canvas, budget).read_region(canvas);
        let at = |m: &[f32], x: usize, y: usize| m[y * canvas.width() as usize + x];
        assert!(at(&blocks, 65, 70) > 0.9, "inside the patch the layer shows: {}", at(&blocks, 65, 70));
        assert!(at(&blocks, 250, 180) < 0.01, "far outside it the layer is hidden: {}", at(&blocks, 250, 180));
        let worst = dense.iter().zip(&blocks).map(|(a, b)| (a - b).abs()).fold(0.0_f32, f32::max);
        assert!(worst <= 2.0 / f32::from(u16::MAX), "blocks differ from one dense build by {worst} (vector mask: {vector})");
    }
}
